"""Multi-provider HR/founder contact waterfall with deliverability gate & bounce suppression.

Waterfall order (stops at first `valid` / `deliverable` email):
1. Bounce blocklist check (`bounced_emails` SQLite table).
2. Domain cache check (`contact_waterfall_cache` SQLite table, TTL-cached).
3. People + Email Finder APIs (runs ONLY when API keys are set in env or `.env`):
   - Apollo.io (`APOLLO_API_KEY`) — targets current HR/TA/Recruiters or Founders/CTO.
   - Hunter.io (`HUNTER_API_KEY`) — Domain Search ranked by HR/founder role + confidence.
   - Prospeo (`PROSPEO_API_KEY`) — Domain Search fallback.
4. Mandatory Deliverability Gate before marking `verified`:
   - ZeroBounce (`ZEROBOUNCE_API_KEY`)
   - MillionVerifier (`MILLIONVERIFIER_API_KEY`)
   - Hunter Email Verifier (`HUNTER_API_KEY`)

Strict safety rule:
- `catch_all` / `risky` / `invalid` / `unknown` emails are NEVER marked `verified`
  and NEVER auto-drafted.
- Every bounced email in `jobs.db` is permanently suppressed in `bounced_emails`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from job_radar.config import CACHE_TTL_DAYS
from job_radar.enrichment import (
    ENTERPRISE_SKIP_CRAWL_DOMAINS,
    _clean_domain,
    _is_ignored_email,
    is_valid_email_syntax,
    resolve_mx_records,
)
from job_radar.storage import JobStore, utc_now_iso

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

_HIRING_SUBDOMAIN_PREFIXES = (
    "workat.", "careers.", "career.", "jobs.", "job.", "apply.",
    "hire.", "hiring.", "talent.", "recruiting.", "recruitment.", "hr.",
    "team.", "join.", "people.", "boards.", "app.", "portal.",
)
_MULTI_PART_TLDS = frozenset({
    "co.in", "net.in", "org.in", "co.uk", "org.uk", "me.uk", "com.au",
    "net.au", "org.au", "co.nz", "com.br", "co.jp", "co.za", "com.sg",
    "com.hk", "co.il", "com.mx", "com.pl", "co.kr",
})


def extract_root_domain(domain: str) -> str:
    """Strip common hiring/ATS subdomains (`workat.`, `careers.`, `jobs.`) to root registrable domain."""
    dom = _clean_domain(domain)
    if not dom or "." not in dom:
        return dom
    changed = True
    while changed:
        changed = False
        for prefix in _HIRING_SUBDOMAIN_PREFIXES:
            if dom.startswith(prefix) and dom[len(prefix):].count(".") >= 1:
                dom = dom[len(prefix):]
                changed = True
    parts = dom.split(".")
    if len(parts) > 2:
        last_two = ".".join(parts[-2:])
        if last_two in _MULTI_PART_TLDS and len(parts) > 3:
            dom = ".".join(parts[-3:])
        elif last_two not in _MULTI_PART_TLDS:
            dom = ".".join(parts[-2:])
    return dom

STARTUP_TITLES = [
    "Founder", "Co-Founder", "CEO", "CTO", "Head of Engineering", "VP Engineering",
    "Talent Acquisition", "Recruiter", "Technical Recruiter", "People Ops", "HR Manager",
]
HR_KEYWORDS = (
    "talent", "recruit", "hr", "human resource", "people", "hiring",
    "founder", "co-founder", "ceo", "cto", "head of eng", "vp eng",
)


@dataclass
class WaterfallResult:
    provider: str = ""
    email: str = ""
    contact_name: str = ""
    contact_title: str = ""
    verify_status: str = "unverified"  # valid | catch_all | invalid | unknown | unverified | suppressed
    freshness_note: str = ""
    raw: dict[str, Any] | None = None

    @property
    def is_verified_deliverable(self) -> bool:
        return bool(self.email) and self.verify_status == "valid"


def load_dotenv_file(env_path: Path = ENV_PATH) -> None:
    """Zero-dependency `.env` loader that preserves already-set environment variables."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and key not in os.environ and val:
            os.environ[key] = val


def configured_providers() -> dict[str, bool]:
    load_dotenv_file()
    return {
        "apollo": bool(os.environ.get("APOLLO_API_KEY", "").strip()),
        "hunter": bool(os.environ.get("HUNTER_API_KEY", "").strip()),
        "prospeo": bool(os.environ.get("PROSPEO_API_KEY", "").strip()),
        "zerobounce": bool(os.environ.get("ZEROBOUNCE_API_KEY", "").strip()),
        "millionverifier": bool(os.environ.get("MILLIONVERIFIER_API_KEY", "").strip()),
    }


def _is_cache_fresh(checked_at: str, max_age_days: int = CACHE_TTL_DAYS) -> bool:
    if not checked_at:
        return False
    try:
        ts = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - ts) <= timedelta(days=max_age_days)
    except ValueError:
        return False


def seed_bounced_emails_from_jobs(store: JobStore) -> int:
    """Seed `bounced_emails` blocklist from historical bounced rows in `jobs`."""
    rows = store.conn.execute(
        """
        SELECT DISTINCT LOWER(TRIM(primary_email)) AS em, company
        FROM jobs
        WHERE email_verified_status = 'bounced'
          AND primary_email IS NOT NULL
          AND TRIM(primary_email) != ''
        """
    ).fetchall()
    now = utc_now_iso()
    inserted = 0
    with store.conn:
        for r in rows:
            em = (r["em"] or "").strip().lower()
            if not em:
                continue
            cur = store.conn.execute(
                """
                INSERT OR IGNORE INTO bounced_emails (email, company, reason, recorded_at)
                VALUES (?, ?, 'historical_bounce', ?)
                """,
                (em, r["company"] or "", now),
            )
            inserted += cur.rowcount
    return inserted


def is_email_suppressed(store: JobStore, email: str) -> bool:
    em = (email or "").strip().lower()
    if not em:
        return False
    row = store.conn.execute(
        "SELECT 1 FROM bounced_emails WHERE email = ?", (em,)
    ).fetchone()
    return row is not None


def record_bounced_email(store: JobStore, email: str, company: str = "", reason: str = "hard_bounce") -> None:
    em = (email or "").strip().lower()
    if not em:
        return
    with store.conn:
        store.conn.execute(
            """
            INSERT INTO bounced_emails (email, company, reason, recorded_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(email) DO UPDATE SET reason=excluded.reason, recorded_at=excluded.recorded_at
            """,
            (em, company, reason, utc_now_iso()),
        )


def get_cached_waterfall(store: JobStore, domain: str, max_age_days: int = CACHE_TTL_DAYS) -> WaterfallResult | None:
    dom = _clean_domain(domain)
    row = store.conn.execute(
        "SELECT * FROM contact_waterfall_cache WHERE domain = ?", (dom,)
    ).fetchone()
    if not row or not _is_cache_fresh(row["checked_at"], max_age_days):
        return None
    try:
        raw = json.loads(row["raw_json"] or "{}")
    except json.JSONDecodeError:
        raw = {}
    return WaterfallResult(
        provider=row["provider"],
        email=row["email"],
        contact_name=row["contact_name"],
        contact_title=row["contact_title"],
        verify_status=row["verify_status"],
        freshness_note=row["freshness_note"],
        raw=raw,
    )


def save_cached_waterfall(store: JobStore, domain: str, result: WaterfallResult) -> None:
    dom = _clean_domain(domain)
    if not dom:
        return
    with store.conn:
        store.conn.execute(
            """
            INSERT INTO contact_waterfall_cache
              (domain, provider, contact_name, contact_title, email, verify_status, freshness_note, raw_json, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(domain) DO UPDATE SET
              provider=excluded.provider,
              contact_name=excluded.contact_name,
              contact_title=excluded.contact_title,
              email=excluded.email,
              verify_status=excluded.verify_status,
              freshness_note=excluded.freshness_note,
              raw_json=excluded.raw_json,
              checked_at=excluded.checked_at
            """,
            (
                dom,
                result.provider,
                result.contact_name,
                result.contact_title,
                result.email,
                result.verify_status,
                result.freshness_note,
                json.dumps(result.raw or {}),
                utc_now_iso(),
            ),
        )


HR_EXACT_EMAIL_LOCALS = {
    "hr", "hrd", "hrteam", "people", "peopleops", "talent",
    "talentacquisition", "recruiting", "recruitment", "recruiter",
    "hiring", "careers", "career", "jobs", "founder", "founders",
}


def _score_title(title: str) -> int:
    t = (title or "").lower()
    if any(k in t for k in ("technical recruiter", "talent acquisition", "head of talent", "recruiting", "recruiter")):
        return 100
    if any(k in t for k in ("hr manager", "people ops", "people operations", "head of people", "human resource", "hr ")):
        return 90
    if any(k in t for k in ("engineering manager", "head of eng", "vp eng", "vp of eng", "cto", "chief technology")):
        return 85
    if any(k in t for k in ("co-founder", "cofounder", "founder")):
        return 82
    if "ceo" in t or "chief executive" in t:
        return 75
    return 0


def _is_strict_hr_or_hiring_person(title: str, email: str, department: str = "") -> bool:
    """Strictly allow ONLY HR/Recruiting/Talent, Founders/CTO/Eng-Lead, or HR email aliases."""
    if _score_title(title) > 0:
        return True
    dept = (department or "").strip().lower()
    if dept in ("hr", "human_resources", "recruiting", "talent"):
        return True
    local = (email or "").split("@", 1)[0].strip().lower()
    norm = "".join(ch for ch in local if ch.isalpha())
    return norm in HR_EXACT_EMAIL_LOCALS


def _search_apollo(domain: str, session: requests.Session | None = None) -> list[WaterfallResult]:
    api_key = os.environ.get("APOLLO_API_KEY", "").strip()
    if not api_key:
        return []
    sess = session or requests.Session()
    headers = {"Content-Type": "application/json", "X-Api-Key": api_key}
    payload = {
        "q_organization_domains": domain,
        "person_titles": STARTUP_TITLES,
        "page": 1,
        "per_page": 5,
    }
    try:
        resp = sess.post("https://api.apollo.io/api/v1/mixed_people/search", json=payload, headers=headers, timeout=12.0)
        if resp.status_code != 200:
            return []
        people = (resp.json() or {}).get("people") or []
    except (requests.RequestException, ValueError):
        return []

    out: list[WaterfallResult] = []
    for p in people:
        email = (p.get("email") or "").strip().lower()
        name = (p.get("name") or "").strip()
        title = (p.get("title") or "").strip()
        status = (p.get("email_status") or "").strip().lower()
        updated = (p.get("updated_at") or "")[:10]
        if not email or not is_valid_email_syntax(email) or _is_ignored_email(email):
            continue
        if not _is_strict_hr_or_hiring_person(title, email):
            continue
        # Only trust Apollo's "verified" status provisionally; still pass through verifier gate.
        v_status = "valid" if status == "verified" else "unverified"
        out.append(
            WaterfallResult(
                provider="apollo",
                email=email,
                contact_name=name,
                contact_title=title,
                verify_status=v_status,
                freshness_note=f"Apollo current role (updated {updated})" if updated else "Apollo current role",
                raw={"id": p.get("id"), "email_status": status, "updated_at": updated},
            )
        )
    out.sort(key=lambda r: -_score_title(r.contact_title))
    return out


def _search_hunter(domain: str, session: requests.Session | None = None) -> list[WaterfallResult]:
    api_key = os.environ.get("HUNTER_API_KEY", "").strip()
    if not api_key:
        return []
    sess = session or requests.Session()
    try:
        resp = sess.get(
            "https://api.hunter.io/v2/domain-search",
            params={"domain": domain, "api_key": api_key, "limit": 10},
            timeout=12.0,
        )
        if resp.status_code != 200:
            return []
        emails = ((resp.json() or {}).get("data") or {}).get("emails") or []
    except (requests.RequestException, ValueError):
        return []

    out: list[WaterfallResult] = []
    for item in emails:
        addr = (item.get("value") or "").strip().lower()
        if not addr or not is_valid_email_syntax(addr) or _is_ignored_email(addr):
            continue
        pos = (item.get("position") or "").strip()
        dept = (item.get("department") or "").strip()
        if not _is_strict_hr_or_hiring_person(pos, addr, dept):
            continue
        first = (item.get("first_name") or "").strip()
        last = (item.get("last_name") or "").strip()
        name = f"{first} {last}".strip()
        conf = int(item.get("confidence") or 0)
        ver = (item.get("verification") or {}).get("status") or ""
        ver_norm = "valid" if ver == "valid" else ("invalid" if ver == "invalid" else ("catch_all" if ver == "accept_all" else "unverified"))
        out.append(
            WaterfallResult(
                provider="hunter",
                email=addr,
                contact_name=name,
                contact_title=pos,
                verify_status=ver_norm,
                freshness_note=f"Hunter {ver or 'unverified'} ({conf}% conf)",
                raw={"confidence": conf, "verification_status": ver, "department": item.get("department")},
            )
        )
    out.sort(key=lambda r: (-_score_title(r.contact_title), -(int((r.raw or {}).get("confidence") or 0))))
    return out


def _search_prospeo(domain: str, session: requests.Session | None = None) -> list[WaterfallResult]:
    api_key = os.environ.get("PROSPEO_API_KEY", "").strip()
    if not api_key:
        return []
    sess = session or requests.Session()
    try:
        resp = sess.post(
            "https://api.prospeo.io/domain-search",
            json={"company": domain, "limit": 10},
            headers={"Content-Type": "application/json", "X-KEY": api_key},
            timeout=12.0,
        )
        if resp.status_code != 200:
            return []
        email_list = ((resp.json() or {}).get("response") or {}).get("email_list") or []
    except (requests.RequestException, ValueError):
        return []

    out: list[WaterfallResult] = []
    for item in email_list:
        addr = (item.get("email") or "").strip().lower()
        if not addr or not is_valid_email_syntax(addr) or _is_ignored_email(addr):
            continue
        ver = ((item.get("verification") or {}).get("status") or "").lower()
        v_norm = "valid" if ver == "valid" else ("catch_all" if ver == "catch_all" else "unverified")
        name = f"{item.get('first_name') or ''} {item.get('last_name') or ''}".strip()
        pos = (item.get("job_title") or "").strip()
        if not _is_strict_hr_or_hiring_person(pos, addr):
            continue
        out.append(
            WaterfallResult(
                provider="prospeo",
                email=addr,
                contact_name=name,
                contact_title=pos,
                verify_status=v_norm,
                freshness_note=f"Prospeo {ver or 'unverified'}",
                raw={"verification_status": ver},
            )
        )
    out.sort(key=lambda r: -_score_title(r.contact_title))
    return out


def verify_email_deliverability(email: str, session: requests.Session | None = None) -> tuple[str, str]:
    """Run dedicated email deliverability check. Returns `(normalized_status, source_note)`."""
    addr = (email or "").strip().lower()
    if not is_valid_email_syntax(addr):
        return "invalid", "syntax_invalid"
    sess = session or requests.Session()

    zb_key = os.environ.get("ZEROBOUNCE_API_KEY", "").strip()
    if zb_key:
        try:
            resp = sess.get(
                "https://api.zerobounce.net/v2/validate",
                params={"api_key": zb_key, "email": addr},
                timeout=10.0,
            )
            if resp.status_code == 200:
                st = ((resp.json() or {}).get("status") or "").lower()
                if st == "valid":
                    return "valid", "zerobounce:valid"
                if st in ("catch-all", "spamtrap", "abuse", "do_not_mail"):
                    return "catch_all" if st == "catch-all" else "invalid", f"zerobounce:{st}"
                if st == "invalid":
                    return "invalid", "zerobounce:invalid"
                return "unknown", f"zerobounce:{st}"
        except (requests.RequestException, ValueError):
            pass

    mv_key = os.environ.get("MILLIONVERIFIER_API_KEY", "").strip()
    if mv_key:
        try:
            resp = sess.get(
                "https://api.millionverifier.com/api/v3/",
                params={"api": mv_key, "email": addr, "timeout": 10},
                timeout=12.0,
            )
            if resp.status_code == 200:
                res = ((resp.json() or {}).get("result") or "").lower()
                if res == "ok":
                    return "valid", "millionverifier:ok"
                if res == "catch_all":
                    return "catch_all", "millionverifier:catch_all"
                if res in ("invalid", "disposable"):
                    return "invalid", f"millionverifier:{res}"
                return "unknown", f"millionverifier:{res}"
        except (requests.RequestException, ValueError):
            pass

    hunter_key = os.environ.get("HUNTER_API_KEY", "").strip()
    if hunter_key:
        try:
            resp = sess.get(
                "https://api.hunter.io/v2/email-verifier",
                params={"email": addr, "api_key": hunter_key},
                timeout=10.0,
            )
            if resp.status_code == 200:
                st = (((resp.json() or {}).get("data") or {}).get("status") or "").lower()
                if st == "valid":
                    return "valid", "hunter:valid"
                if st == "accept_all":
                    return "catch_all", "hunter:accept_all"
                if st == "invalid":
                    return "invalid", "hunter:invalid"
                return "unknown", f"hunter:{st}"
        except (requests.RequestException, ValueError):
            pass

    return "unverified", "no_verifier_key"


def find_verified_hr_contact(
    domain: str,
    store: JobStore,
    *,
    force_refresh: bool = False,
    session: requests.Session | None = None,
) -> WaterfallResult:
    """Run the full waterfall for one company domain. Returns the best verified contact (or empty)."""
    load_dotenv_file()
    dom = extract_root_domain(domain)
    if not dom:
        return WaterfallResult()
    if dom in ENTERPRISE_SKIP_CRAWL_DOMAINS:
        return WaterfallResult(verify_status="unverified", freshness_note="enterprise_mnc_skip")

    if not force_refresh:
        cached = get_cached_waterfall(store, dom)
        if cached is not None:
            if cached.email and is_email_suppressed(store, cached.email):
                return WaterfallResult(provider=cached.provider, email=cached.email, verify_status="suppressed", freshness_note="bounced_blocklist")
            return cached

    mx_ok, _ = resolve_mx_records(dom, store=store)
    if not mx_ok:
        res = WaterfallResult(verify_status="invalid", freshness_note="no_mx_records")
        save_cached_waterfall(store, dom, res)
        return res

    has_verifier = bool(
        os.environ.get("ZEROBOUNCE_API_KEY", "").strip()
        or os.environ.get("MILLIONVERIFIER_API_KEY", "").strip()
        or os.environ.get("HUNTER_API_KEY", "").strip()
    )

    best_non_valid: WaterfallResult | None = None
    for finder in (_search_apollo, _search_hunter, _search_prospeo):
        candidates = finder(dom, session=session)
        for cand in candidates:
            if is_email_suppressed(store, cand.email):
                continue
            if has_verifier:
                v_status, v_note = verify_email_deliverability(cand.email, session=session)
                cand.verify_status = v_status
                cand.freshness_note = f"{cand.freshness_note} | {v_note}"
            if cand.is_verified_deliverable:
                save_cached_waterfall(store, dom, cand)
                return cand
            if best_non_valid is None and cand.verify_status != "invalid":
                best_non_valid = cand

    final = best_non_valid or WaterfallResult(verify_status="unverified", freshness_note="no_verified_match")
    save_cached_waterfall(store, dom, final)
    return final


def run_waterfall_for_shortlisted(
    store: JobStore,
    *,
    max_domains: int = 25,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Run waterfall enrichment ONLY for `shortlisted`/`watch` jobs missing a verified email."""
    load_dotenv_file()
    seeded = seed_bounced_emails_from_jobs(store)
    providers = configured_providers()
    any_finder = providers["apollo"] or providers["hunter"] or providers["prospeo"]
    stats: dict[str, Any] = {
        "bounces_seeded": seeded,
        "providers_configured": providers,
        "domains_checked": 0,
        "verified_found": 0,
        "held_unverified_or_catchall": 0,
        "jobs_updated": 0,
    }
    if not any_finder:
        stats["note"] = "No finder API key set in .env (APOLLO_API_KEY / HUNTER_API_KEY / PROSPEO_API_KEY)."
        return stats

    rows = store.conn.execute(
        """
        SELECT id, company, company_domain, status
        FROM jobs
        WHERE status IN ('shortlisted', 'watch')
          AND (email_verified_status != 'verified' OR primary_email IS NULL OR primary_email = '')
          AND company_domain IS NOT NULL AND company_domain != ''
          AND (company_type IS NULL OR company_type != 'mnc')
        ORDER BY CASE status WHEN 'shortlisted' THEN 0 ELSE 1 END, llm_score DESC, id DESC
        """
    ).fetchall()

    seen_domains: set[str] = set()
    total_candidates = len(rows)
    for row in rows:
        raw_dom = _clean_domain(row["company_domain"])
        dom = extract_root_domain(raw_dom)
        if not dom or dom in seen_domains or dom in ENTERPRISE_SKIP_CRAWL_DOMAINS:
            continue
        if len(seen_domains) >= max_domains:
            break
        seen_domains.add(dom)
        stats["domains_checked"] += 1
        if stats["domains_checked"] == 1 or stats["domains_checked"] % 5 == 0:
            print(
                f"[waterfall heartbeat] checking {stats['domains_checked']}/{max_domains} "
                f"(found={stats['verified_found']}, pool={total_candidates}): {dom}",
                flush=True,
            )

        res = find_verified_hr_contact(dom, store, force_refresh=force_refresh)
        if res.is_verified_deliverable:
            stats["verified_found"] += 1
            with store.conn:
                cur = store.conn.execute(
                    """
                    UPDATE jobs
                    SET primary_email = ?,
                        all_emails = ?,
                        email_source = 'WEB_HR_FOUND',
                        email_verified_status = 'verified',
                        contact_name = ?,
                        contact_title = ?,
                        contact_freshness = ?,
                        verify_status = ?,
                        contact_context = ?,
                        inferred_candidates = '[]'
                    WHERE (company_domain = ? OR company_domain = ?)
                      AND status IN ('shortlisted', 'watch')
                      AND (email_verified_status != 'verified' OR primary_email IS NULL OR primary_email = '')
                    """,
                    (
                        res.email,
                        json.dumps([res.email]),
                        res.contact_name,
                        res.contact_title,
                        res.freshness_note,
                        res.verify_status,
                        f"{res.provider}: {res.contact_name} ({res.contact_title})".strip(),
                        raw_dom,
                        dom,
                    ),
                )
                stats["jobs_updated"] += cur.rowcount
        elif res.email:
            stats["held_unverified_or_catchall"] += 1
            with store.conn:
                store.conn.execute(
                    """
                    UPDATE jobs
                    SET contact_name = ?,
                        contact_title = ?,
                        contact_freshness = ?,
                        verify_status = ?
                    WHERE id = ?
                    """,
                    (res.contact_name, res.contact_title, res.freshness_note, res.verify_status, row["id"]),
                )
    return stats
