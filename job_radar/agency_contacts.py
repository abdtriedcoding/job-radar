"""Deep agency contact hunter: follow careers/team/contact links, rank published emails.

Scheme (per agency, only emails actually published on the official site count):
1. BFS same-domain crawl from website + careers_url following links whose href/anchor
   mentions careers/jobs/join/hiring/team/about/contact/impressum (depth 2, capped),
   plus fixed path probes. Extract mailto / Cloudflare / plain / obfuscated emails.
2. Rank tiers: HR inbox > careers inbox > HR-context > founder/CTO-context >
   careers-page > published personal @domain > general published inbox
   (hello@/info@/contact@ ...). Sales/support/noreply etc. are hard-ignored.
3. Gate: syntax + MX + permanent bounce blocklist. Never infer/guess addresses.
4. Fallback: Apollo/Hunter/Prospeo waterfall (deliverable-only) via contact_waterfall.
Residual agencies are finished by the LLM web-search pass documented in the
job-radar-daily skill (Step 3.6), recorded with ``--import-agency-contacts``.
"""

from __future__ import annotations

import json
import logging
import re
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from job_radar.agency_seeder import _detect_ats_from_links
from job_radar.enrichment import (
    EMAIL_RE,
    _HR_LOCAL_EXACT,
    _CAREERS_LOCAL_EXACT,
    _clean_domain,
    _decode_cfemail,
    _default_session,
    _iter_obfuscated_emails,
    is_valid_email_syntax,
    resolve_mx_records,
)
from job_radar.storage import JobStore, utc_now_iso

log = logging.getLogger(__name__)

HARD_IGNORE_LOCALS = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster", "webmaster",
    "hostmaster", "support", "help", "helpdesk", "customercare", "customerservice",
    "customersuccess", "customer-success", "sales", "business", "newbiz", "adsales",
    "marketing", "mkt", "billing", "finance", "accounts", "invoices", "invoice",
    "legal", "privacy", "euprivacy", "gdpr", "dpo", "compliance", "press", "pressroom",
    "media", "newsroom", "editorial", "pr", "security", "abuse", "admin",
    "newsletter", "unsubscribe", "careers-privacy", "appeals", "trust", "safety",
    "ethics", "whistleblower", "accessibility", "accommodations", "travel",
    "acquisitions", "employmentverifications", "jdoe",
    "chronicles", "feedback", "partnerships", "partner", "investors", "investor",
    "dmca", "copyright", "trademark", "phishing", "events", "orders", "shop", "store",
}
GENERAL_LOCALS = {
    "hello", "info", "contact", "contactus", "team", "office", "hi",
    "enquiries", "enquiry", "inquiries", "inquiry", "studio", "agency",
    "work", "start", "getintouch", "sayhi", "hey",
}
HR_CONTEXT_RE = re.compile(r"\b(hr|human resources|talent|recruit\w*|hiring|people ops|people team)\b", re.IGNORECASE)
FOUNDER_CONTEXT_RE = re.compile(
    r"\b(founder|co-?founder|cto|chief technology|chief executive|ceo|head of engineering|engineering lead|tech lead|managing director)\b",
    re.IGNORECASE,
)
LINK_KEYWORDS_RE = re.compile(
    r"(career|jobs?|join|hiring|work-with-us|our-team|team|about|contact|impressum|legal|privacy|people|culture)",
    re.IGNORECASE,
)
PROBE_PATHS = (
    "/careers", "/career", "/jobs", "/join-us", "/join", "/hiring", "/work-with-us",
    "/team", "/about", "/about-us", "/about/team", "/contact", "/contact-us",
    "/impressum", "/privacy", "/legal", "/",
)
LINKEDIN_IN_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/in/([A-Za-z0-9\-_%]+)", re.IGNORECASE)

TIER_HR = ("SITE_HR_EXTRACTED", 60)  # score >= 60 counts as HR-tier published contact


@dataclass
class AgencyContactCandidate:
    email: str
    score: int
    label: str
    source: str = "SITE_HR_EXTRACTED"  # SITE_HR_EXTRACTED | SITE_CONTACT_EXTRACTED
    source_url: str = ""
    context: str = ""
    linkedin: str = ""


@dataclass
class HuntResult:
    candidates: list[AgencyContactCandidate] = field(default_factory=list)
    pages_visited: list[str] = field(default_factory=list)
    ats_hint: str = ""
    ats_slug: str = ""
    ats_url: str = ""
    linkedin_urls: list[str] = field(default_factory=list)


def _local_norm(local: str) -> str:
    return re.sub(r"[^a-z]", "", local.lower())


def _is_hard_ignored(email: str) -> bool:
    local = email.rsplit("@", 1)[0].lower()
    if _local_norm(local) in HARD_IGNORE_LOCALS:
        return True
    parts = [p for p in re.split(r"[._+-]", local) if p]
    return any(p in HARD_IGNORE_LOCALS for p in parts)


def _domain_matches(email_domain: str, agency_domain: str) -> bool:
    ed = _clean_domain(email_domain)
    ad = _clean_domain(agency_domain)
    if not ed or not ad:
        return False
    if ed == ad or ed.endswith("." + ad):
        return True
    stem = ad.split(".")[0]
    return len(stem) >= 5 and stem in ed


def score_agency_email(email: str, context: str = "", page_url: str = "") -> tuple[int, str]:
    """Tiered agency ranking. Only called for syntactically valid, non-hard-ignored emails."""
    local = email.rsplit("@", 1)[0]
    norm = _local_norm(local)
    parts = {re.sub(r"[^a-z]", "", p) for p in re.split(r"[^a-z]+", local.lower()) if p}
    ctx = context or ""
    path = urlparse(page_url).path.lower() if page_url else ""
    if norm in _HR_LOCAL_EXACT or parts & _HR_LOCAL_EXACT:
        return 100, "HR / Hiring Inbox"
    if norm in _CAREERS_LOCAL_EXACT or parts & _CAREERS_LOCAL_EXACT:
        return 95, "Careers Inbox"
    if HR_CONTEXT_RE.search(ctx):
        return 90, "HR / Hiring Context"
    if FOUNDER_CONTEXT_RE.search(ctx):
        return 85, "Founder / CTO Context"
    if any(k in path for k in ("career", "job", "join", "hiring")):
        return 75, "Published on Careers Page"
    if norm in GENERAL_LOCALS:
        return 50, "General Published Inbox"
    if "." in local or "_" in local or "-" in local:
        return 60, "Published Personal Contact"
    return 55, "Published Personal Contact"


def _extract_page_candidates(
    agency_domain: str, page_url: str, html: str
) -> tuple[list[AgencyContactCandidate], list[str], list[str]]:
    """Return (candidates, follow_links, linkedin_urls) for one page."""
    soup = BeautifulSoup(html or "", "html.parser")
    raw: list[tuple[str, str]] = []

    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "")
        if href.lower().startswith("mailto:"):
            addr = unquote(href[7:].split("?", 1)[0]).strip().lstrip("/")
            if is_valid_email_syntax(addr):
                ctx_el = a.parent or a
                raw.append((addr.lower(), ctx_el.get_text(" ", strip=True)[:200]))
        else:
            m = re.search(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]{4,})", href)
            if m:
                decoded = _decode_cfemail(m.group(1))
                if decoded:
                    ctx_el = a.parent or a
                    raw.append((decoded, ctx_el.get_text(" ", strip=True)[:200]))

    for el in soup.find_all(attrs={"data-cfemail": True}):
        decoded = _decode_cfemail(str(el.get("data-cfemail") or ""))
        if decoded:
            ctx_el = el.parent or el
            raw.append((decoded, ctx_el.get_text(" ", strip=True)[:200]))

    text = soup.get_text(" ", strip=True)
    for m in EMAIL_RE.finditer(text):
        addr = m.group(1).lower()
        if is_valid_email_syntax(addr):
            raw.append((addr, text[max(0, m.start() - 100):m.end() + 60]))
    for addr, ctx in _iter_obfuscated_emails(text):
        raw.append((addr.lower(), ctx))

    best: dict[str, AgencyContactCandidate] = {}
    for addr, ctx in raw:
        if _is_hard_ignored(addr):
            continue
        dom = addr.rsplit("@", 1)[1] if "@" in addr else ""
        if not _domain_matches(dom, agency_domain):
            continue
        score, label = score_agency_email(addr, ctx, page_url)
        src = TIER_HR[0] if score >= TIER_HR[1] else "SITE_CONTACT_EXTRACTED"
        prev = best.get(addr)
        if prev is None or score > prev.score:
            best[addr] = AgencyContactCandidate(
                email=addr, score=score, label=label, source=src,
                source_url=page_url, context=(ctx or "")[:200],
            )

    follow: list[str] = []
    base_host = _clean_domain(urlparse(page_url).netloc)
    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        anchor = a.get_text(" ", strip=True)
        if not LINK_KEYWORDS_RE.search(href) and not LINK_KEYWORDS_RE.search(anchor):
            continue
        abs_url = urljoin(page_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https"):
            continue
        if _clean_domain(parsed.netloc) != base_host and not _domain_matches(parsed.netloc, agency_domain):
            continue
        follow.append(abs_url.split("#", 1)[0])

    linkedins = sorted({f"https://www.linkedin.com/in/{s}" for s in LINKEDIN_IN_RE.findall(html or "")})
    return list(best.values()), follow, linkedins


def hunt_agency_contact(
    website: str,
    careers_url: str = "",
    *,
    domain: str = "",
    session: requests.Session | None = None,
    timeout: float = 8.0,
    max_pages: int = 30,
) -> HuntResult:
    """Deep-crawl one agency's official site for published hiring/founder/CTO/general emails."""
    site = (website or "").strip()
    dom = _clean_domain(domain or urlparse(site).netloc)
    result = HuntResult()
    if not dom:
        return result

    seeds: list[str] = []
    for cand in (careers_url or "", site, f"https://{dom}/"):
        if cand and cand not in seeds:
            seeds.append(cand if re.match(r"^https?://", cand) else f"https://{cand}")
    for p in PROBE_PATHS:
        u = f"https://{dom}{p if p != '/' else '/'}"
        if u not in seeds:
            seeds.append(u)

    sess = session or _default_session()
    close_it = session is None
    visited: set[str] = set()
    queue: deque[tuple[str, int]] = deque((u, 0) for u in seeds)
    by_email: dict[str, AgencyContactCandidate] = {}
    linkedin_set: set[str] = set()

    try:
        while queue and len(visited) < max_pages:
            url, depth = queue.popleft()
            norm_url = url.split("#", 1)[0]
            if norm_url in visited:
                continue
            visited.add(norm_url)
            try:
                resp = sess.get(url, timeout=timeout, allow_redirects=True)
                final_url = str(resp.url or url)
                if final_url.split("#", 1)[0] in visited and final_url != url:
                    continue
                visited.add(final_url.split("#", 1)[0])
            except requests.RequestException:
                continue
            if resp.status_code != 200 or not resp.text:
                continue
            ct = (resp.headers.get("Content-Type") or "text/html").lower()
            if "text/html" not in ct and "text/plain" not in ct:
                continue
            result.pages_visited.append(final_url)
            html_slice = resp.text[:250_000]

            if not result.ats_hint:
                hint, slug, found = _detect_ats_from_links(html_slice)
                if hint:
                    result.ats_hint, result.ats_slug, result.ats_url = hint, slug, found

            cands, follow, linkedins = _extract_page_candidates(dom, final_url, html_slice)
            linkedin_set.update(linkedins)
            for c in cands:
                prev = by_email.get(c.email)
                if prev is None or c.score > prev.score:
                    by_email[c.email] = c
            if depth < 2:
                for link in follow:
                    if link not in visited:
                        queue.append((link, depth + 1))
            # Top-tier hit: stop early to save time/tokens.
            if by_email and max(c.score for c in by_email.values()) >= 95:
                break
    finally:
        if close_it:
            sess.close()

    result.candidates = sorted(by_email.values(), key=lambda c: (-c.score, c.email))
    result.linkedin_urls = sorted(linkedin_set)
    return result


def _append_note(existing: str, addition: str) -> str:
    existing = (existing or "").strip()
    return f"{existing} {addition}".strip() if existing else addition


def _update_agency_from_candidate(store: JobStore, agency_id: int, cand: AgencyContactCandidate, all_emails: list[str]) -> None:
    row = store.conn.execute("SELECT notes FROM agencies WHERE id = ?", (agency_id,)).fetchone()
    note = _append_note(
        row["notes"] if row else "",
        f"Hunted {utc_now_iso()[:10]}: {cand.label} published at {cand.source_url or 'official site'} ({cand.source}).",
    )
    store.update_agency(
        agency_id,
        primary_email=cand.email,
        all_emails=json.dumps(all_emails),
        email_source=cand.source,
        notes=note,
        verified_at=utc_now_iso(),
    )


def run_agency_hunt(
    store: JobStore,
    *,
    agency_ids: list[int] | None = None,
    only_missing: bool = True,
    use_waterfall: bool = True,
    timeout: float = 5.0,
    max_pages: int = 16,
    max_workers: int = 10,
) -> dict[str, Any]:
    """Hunt contacts for agencies with no email (or specific ids) concurrently. Updates verified finds."""
    from job_radar.contact_waterfall import is_email_suppressed

    if agency_ids:
        placeholders = ",".join("?" for _ in agency_ids)
        rows = store.conn.execute(
            f"SELECT * FROM agencies WHERE id IN ({placeholders}) ORDER BY name", tuple(agency_ids)
        ).fetchall()
    elif only_missing:
        rows = store.conn.execute(
            "SELECT * FROM agencies WHERE status = 'to_pitch' AND (primary_email = '' OR primary_email IS NULL) ORDER BY name"
        ).fetchall()
    else:
        rows = store.conn.execute("SELECT * FROM agencies ORDER BY name").fetchall()

    row_dicts = [dict(r) for r in rows]
    total = len(row_dicts)
    stats: dict[str, Any] = {
        "agencies_checked": 0, "site_found": 0, "waterfall_found": 0,
        "still_missing": 0, "details": [],
    }

    def _crawl_one(d: dict[str, Any]) -> tuple[dict[str, Any], HuntResult]:
        hunt = hunt_agency_contact(
            d.get("website") or "", d.get("careers_url") or "",
            domain=d.get("domain") or "", timeout=timeout, max_pages=max_pages,
        )
        return d, hunt

    crawled: list[tuple[dict[str, Any], HuntResult]] = []
    if max_workers > 1 and total > 1:
        with ThreadPoolExecutor(max_workers=min(max_workers, total)) as pool:
            futs = [pool.submit(_crawl_one, d) for d in row_dicts]
            done = 0
            for fut in as_completed(futs):
                done += 1
                try:
                    crawled.append(fut.result())
                except Exception as exc:  # noqa: BLE001
                    log.warning("agency crawl worker error: %s", exc)
                if done == 1 or done % 10 == 0 or done == total:
                    print(f"[agency hunt heartbeat] crawled {done}/{total}", flush=True)
    else:
        for idx, d in enumerate(row_dicts, 1):
            crawled.append(_crawl_one(d))
            if idx == 1 or idx % 10 == 0 or idx == total:
                print(f"[agency hunt heartbeat] crawled {idx}/{total}", flush=True)

    for d, hunt in crawled:
        stats["agencies_checked"] += 1
        domain = d.get("domain") or ""
        chosen: AgencyContactCandidate | None = None
        all_found: list[str] = []
        for cand in hunt.candidates:
            if is_email_suppressed(store, cand.email):
                continue
            mx_ok, _ = resolve_mx_records(cand.email.rsplit("@", 1)[1], store=store)
            if not mx_ok:
                continue
            all_found.append(cand.email)
            if chosen is None:
                chosen = cand
        if chosen is not None:
            _update_agency_from_candidate(store, int(d["id"]), chosen, all_found or [chosen.email])
            if hunt.ats_hint and not d.get("ats_hint"):
                store.update_agency(
                    int(d["id"]), ats_hint=hunt.ats_hint, ats_slug=hunt.ats_slug,
                    careers_url=d.get("careers_url") or hunt.ats_url,
                )
            stats["site_found"] += 1
            stats["details"].append({
                "agency_id": d["id"], "name": d["name"], "email": chosen.email,
                "source": chosen.source, "label": chosen.label,
                "evidence_url": chosen.source_url, "pages_visited": len(hunt.pages_visited),
            })
            continue

        if hunt.ats_hint and not d.get("ats_hint"):
            store.update_agency(
                int(d["id"]), ats_hint=hunt.ats_hint, ats_slug=hunt.ats_slug,
                careers_url=d.get("careers_url") or hunt.ats_url,
            )

        wf_found = False
        if use_waterfall and domain:
            try:
                from job_radar.contact_waterfall import find_verified_hr_contact

                res = find_verified_hr_contact(domain, store)
                if res.is_verified_deliverable and res.email and not is_email_suppressed(store, res.email):
                    store.update_agency(
                        int(d["id"]),
                        primary_email=res.email,
                        all_emails=json.dumps([res.email]),
                        email_source="WEB_HR_FOUND",
                        contact_name=res.contact_name,
                        contact_role=res.contact_title,
                        verified_at=utc_now_iso(),
                        notes=_append_note(d.get("notes") or "", f"Waterfall {utc_now_iso()[:10]}: {res.provider} {res.contact_name} ({res.contact_title})."),
                    )
                    stats["waterfall_found"] += 1
                    wf_found = True
                    stats["details"].append({
                        "agency_id": d["id"], "name": d["name"], "email": res.email,
                        "source": "WEB_HR_FOUND", "label": f"{res.contact_name} — {res.contact_title}",
                        "evidence_url": "", "pages_visited": len(hunt.pages_visited),
                    })
            except Exception as exc:  # waterfall is best-effort; site evidence already tried
                log.warning("waterfall failed for %s: %s", d.get("name"), exc)

        if not wf_found:
            stats["still_missing"] += 1
            stats["details"].append({
                "agency_id": d["id"], "name": d["name"], "email": "",
                "source": "NONE", "label": "no published email found on official site",
                "evidence_url": d.get("careers_url") or d.get("website") or "",
                "pages_visited": len(hunt.pages_visited),
                "linkedin_candidates": hunt.linkedin_urls[:3],
            })
    return stats


AGENCY_IMPORT_SOURCES = {"SITE_HR_EXTRACTED", "WEB_HR_FOUND", "SITE_CONTACT_EXTRACTED"}


def import_agency_contacts(store: JobStore, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Record LLM web-search verified agency contacts. Validates syntax/MX/bounce/domain."""
    from job_radar.contact_waterfall import is_email_suppressed

    stats: dict[str, Any] = {"imported": 0, "skipped": 0, "details": []}
    for entry in entries:
        agency_ref = str(entry.get("agency_id") or entry.get("agency") or entry.get("slug") or entry.get("name") or "").strip()
        email = str(entry.get("email") or "").strip().lower()
        source = str(entry.get("source") or entry.get("email_source") or "WEB_HR_FOUND").strip()
        row = None
        if agency_ref:
            if agency_ref.isdigit():
                row = store.conn.execute("SELECT * FROM agencies WHERE id = ?", (int(agency_ref),)).fetchone()
            if row is None:
                row = store.conn.execute(
                    "SELECT * FROM agencies WHERE slug = ? OR LOWER(name) = LOWER(?) LIMIT 1",
                    (agency_ref, agency_ref),
                ).fetchone()
        reason = ""
        if row is None:
            reason = f"agency not found: {agency_ref!r}"
        elif not is_valid_email_syntax(email):
            reason = "invalid email syntax"
        elif _is_hard_ignored(email):
            reason = "hard-ignored local part (sales/support/noreply/...)"
        elif source not in AGENCY_IMPORT_SOURCES:
            reason = f"source not allowed: {source}"
        elif is_email_suppressed(store, email):
            reason = "on bounce blocklist"
        elif not _domain_matches(email.rsplit("@", 1)[1], row["domain"] or ""):
            reason = "email domain does not match agency domain"
        elif not resolve_mx_records(email.rsplit("@", 1)[1], store=store)[0]:
            reason = "no MX records for email domain"
        if reason:
            stats["skipped"] += 1
            stats["details"].append({"agency": agency_ref, "email": email, "skipped": reason})
            continue
        ev = str(entry.get("evidence_url") or entry.get("source_url") or "").strip()
        note_bits = f"Web-verified {utc_now_iso()[:10]} ({source})" + (f" at {ev}" if ev else "") + "."
        note = _append_note(row["notes"] or "", str(entry.get("note") or note_bits))
        if note_bits not in note:
            note = _append_note(note, note_bits)
        store.update_agency(
            int(row["id"]),
            primary_email=email,
            all_emails=json.dumps([email]),
            email_source=source,
            contact_name=str(entry.get("contact_name") or row["contact_name"] or ""),
            contact_role=str(entry.get("contact_role") or row["contact_role"] or ""),
            contact_linkedin=str(entry.get("contact_linkedin") or row["contact_linkedin"] or ""),
            notes=note,
            verified_at=utc_now_iso(),
        )
        stats["imported"] += 1
        stats["details"].append({"agency_id": int(row["id"]), "name": row["name"], "email": email, "source": source})
    return stats
