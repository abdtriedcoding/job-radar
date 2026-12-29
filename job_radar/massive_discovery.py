"""Massive keyless open-source discovery engine (scales to 1,000+ remote companies & agencies).

Zero third-party API keys, zero CAPTCHA bypass, zero Cloudflare scraping:
1. `remoteintech/remote-jobs` (GitHub): 876+ curated remote-first tech companies &
   agencies with verified `website`, `careers_url`, `region`, and `technologies`.
2. `remoteok.com/api`: Live worldwide remote jobs JSON feed updated hourly.
3. GitHub Organization Search (`api.github.com`): Discovers active software agencies/
   studios publishing Next.js / NestJS / React / TypeScript code with real domains.
4. Auto-mines every discovered `careers_url` for Greenhouse / Lever / Ashby / Workable /
   SmartRecruiters ATS slugs and persists them to `data/discovered_ats_boards.json` so
   the zero-token daily poller scales automatically forever.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from job_radar.agency_seeder import _detect_ats_from_links
from job_radar.config import DATA_DIR, MNC_BLOCKLIST_NAMES
from job_radar.dynamic_ats import extract_ats_slug, register_discovered_boards
from job_radar.enrichment import FREE_EMAIL_DOMAINS, IGNORED_DOMAINS, _clean_domain
from job_radar.models import RawJob
from job_radar.storage import JobStore, build_dedupe_key

log = logging.getLogger(__name__)

_UA = {"User-Agent": "JobRadarOpenSource/1.0 (+https://github.com/job-radar)"}
_REMOTEINTECH_TREE_URL = "https://api.github.com/repos/remoteintech/remote-jobs/git/trees/main?recursive=1"
_REMOTEINTECH_RAW_BASE = "https://raw.githubusercontent.com/remoteintech/remote-jobs/main/"
_REMOTEOK_API_URL = "https://remoteok.com/api"
_GITHUB_REPO_SEARCH_URL = "https://api.github.com/search/repositories"
_GITHUB_ORG_URL = "https://api.github.com/orgs/{login}"

_WANTED_TECH_TOKENS = (
    "javascript", "typescript", "react", "next", "node", "nest", "frontend",
    "front-end", "backend", "back-end", "full-stack", "fullstack", "web",
    "ai", "llm", "postgres", "prisma", "mongodb", "redis", "saas", "js", "ts",
)
_EXCLUDED_HOST_SUFFIXES = (
    ".vercel.app", ".netlify.app", ".github.io", ".pages.dev", ".herokuapp.com",
    ".onrender.com", ".railway.app", ".webflow.io", ".notion.site", ".carrd.co",
)
_SKIP_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|vp|head of|architect|intern|qa|sdet|devops|sre|ios|android|flutter|swift|kotlin|java|spring|\.net|c#|php|laravel|wordpress|ruby|rails|salesforce|sap|shopify)\b",
    re.IGNORECASE,
)
_KEEP_STACK_RE = re.compile(
    r"\b(typescript|javascript|react|next\.?js|node\.?js|nestjs|express|full[\s-]*stack|front[\s-]*end|back[\s-]*end|postgres|prisma|ai engineer|llm|rag)\b",
    re.IGNORECASE,
)
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---", re.DOTALL)


def _is_mnc(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(tok in low for tok in MNC_BLOCKLIST_NAMES)


def _is_clean_corporate_domain(domain: str) -> bool:
    dom = _clean_domain(domain)
    if not dom or "." not in dom:
        return False
    if dom in IGNORED_DOMAINS or dom in FREE_EMAIL_DOMAINS:
        return False
    if any(dom.endswith(suf) for suf in _EXCLUDED_HOST_SUFFIXES):
        return False
    return not any(dom.endswith(f".{bad}") for bad in IGNORED_DOMAINS)


def parse_remoteintech_markdown(md_text: str) -> dict[str, Any] | None:
    """Parse YAML frontmatter from a `remoteintech/remote-jobs` company markdown file."""
    m = _FRONTMATTER_RE.match((md_text or "").lstrip())
    if not m:
        return None
    fm = m.group(1)
    data: dict[str, Any] = {"technologies": []}
    in_tech = False
    for raw in fm.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if in_tech:
            stripped = line.strip()
            if stripped.startswith("- "):
                data["technologies"].append(stripped[2:].strip().strip('"\'').lower())
                continue
            in_tech = False
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip().lower()
        v = val.strip().strip('"\'')
        if k == "technologies":
            if v.startswith("[") and v.endswith("]"):
                data["technologies"] = [
                    x.strip().strip('"\'').lower() for x in v[1:-1].split(",") if x.strip()
                ]
            else:
                in_tech = True
        else:
            data[k] = v

    title = str(data.get("title") or "").strip()
    website = str(data.get("website") or "").strip()
    if not title or not website:
        return None
    if not website.startswith(("http://", "https://")):
        website = f"https://{website}"
    dom = _clean_domain(urlparse(website).netloc)
    if not _is_clean_corporate_domain(dom):
        return None

    return {
        "name": title,
        "slug": str(data.get("slug") or re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")),
        "website": website,
        "domain": dom,
        "careers_url": str(data.get("careers_url") or website).strip(),
        "country": str(data.get("region") or "Global Remote").strip(),
        "region_currency": "USD / EUR / GBP",
        "size_band": str(data.get("company_size") or "").strip(),
        "stack_tags": json.dumps(data.get("technologies") or []),
        "technologies": data.get("technologies") or [],
        "why_good_fit": f"remoteintech verified remote-first company (region={data.get('region') or 'global'})",
        "source_url": "https://github.com/remoteintech/remote-jobs",
    }


def _tech_matches(technologies: list[str]) -> bool:
    if not technologies:
        return True
    blob = " ".join(technologies).lower()
    return any(tok in blob for tok in _WANTED_TECH_TOKENS)


def fetch_remoteintech_companies(
    *,
    existing_slugs: set[str] | None = None,
    existing_domains: set[str] | None = None,
    max_fetch: int = 120,
    timeout: float = 6.0,
    max_workers: int = 12,
    session: requests.Session | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Fetch new remote-first companies & agencies from `remoteintech/remote-jobs` on GitHub.

    Returns `(new_entries, total_in_repo)`.
    """
    sess = session or requests.Session()
    known_slugs = {s.lower() for s in (existing_slugs or set())}
    known_doms = {d.lower() for d in (existing_domains or set())}

    try:
        r = sess.get(_REMOTEINTECH_TREE_URL, headers=_UA, timeout=timeout)
        if r.status_code != 200:
            log.warning("remoteintech tree returned HTTP %s", r.status_code)
            return [], 0
        tree = r.json().get("tree") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("remoteintech tree fetch failed: %s", exc)
        return [], 0

    md_paths = [
        str(x["path"])
        for x in tree
        if isinstance(x, dict)
        and str(x.get("path") or "").startswith("src/companies/")
        and str(x.get("path") or "").endswith(".md")
    ]
    total_in_repo = len(md_paths)

    candidates_to_fetch = []
    for p in md_paths:
        slug = Path(p).stem.lower()
        if slug in known_slugs:
            continue
        candidates_to_fetch.append(p)
        if len(candidates_to_fetch) >= max_fetch:
            break

    def _get_one(path: str) -> dict[str, Any] | None:
        try:
            resp = sess.get(_REMOTEINTECH_RAW_BASE + path, headers=_UA, timeout=timeout)
            if resp.status_code != 200:
                return None
            entry = parse_remoteintech_markdown(resp.text)
            if entry is None:
                return None
            if _is_mnc(entry["name"]):
                return None
            if not _tech_matches(entry.get("technologies") or []):
                return None
            if entry["domain"] in known_doms:
                return None
            return entry
        except Exception:  # noqa: BLE001
            return None

    results: list[dict[str, Any]] = []
    seen_dom: set[str] = set()
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [pool.submit(_get_one, p) for p in candidates_to_fetch]
        for fut in as_completed(futs):
            entry = fut.result()
            if entry and entry["domain"] not in seen_dom:
                seen_dom.add(entry["domain"])
                results.append(entry)
    return results, total_in_repo


def fetch_remoteok_jobs(
    *,
    max_jobs: int = 80,
    timeout: float = 8.0,
    session: requests.Session | None = None,
) -> list[RawJob]:
    """Fetch live worldwide remote jobs from RemoteOK public keyless JSON API."""
    sess = session or requests.Session()
    try:
        r = sess.get(_REMOTEOK_API_URL, headers=_UA, timeout=timeout)
        if r.status_code != 200:
            log.warning("RemoteOK API returned HTTP %s", r.status_code)
            return []
        payload = r.json()
    except Exception as exc:  # noqa: BLE001
        log.warning("RemoteOK API fetch failed: %s", exc)
        return []

    if not isinstance(payload, list):
        return []

    jobs: list[RawJob] = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("position") or not item.get("company"):
            continue
        title = str(item.get("position") or "").strip()
        company = str(item.get("company") or "").strip()
        if _is_mnc(company):
            continue
        tags = [str(t) for t in (item.get("tags") or []) if t]
        desc = str(item.get("description") or "")
        blob = f"{title} {' '.join(tags)} {desc[:1200]}"
        if _SKIP_TITLE_RE.search(title):
            continue
        if not _KEEP_STACK_RE.search(blob):
            continue

        job_id = str(item.get("id") or item.get("slug") or "")
        url = str(item.get("apply_url") or item.get("url") or "").strip()
        if not url:
            continue
        loc = str(item.get("location") or "Worldwide Remote").strip() or "Worldwide Remote"
        date_raw = str(item.get("date") or "")[:10]
        sal_min = item.get("salary_min")
        sal_max = item.get("salary_max")
        salary_text = f"${sal_min}-${sal_max}" if sal_min and sal_max else ""
        dedupe = build_dedupe_key(title, company, loc, True)
        jobs.append(
            RawJob(
                board_job_id=f"remoteok:{job_id or dedupe}",
                site="remoteok",
                title=title,
                company=company,
                location=loc,
                is_remote=True,
                date_posted=date_raw,
                job_url=url,
                job_url_direct=url,
                salary_text=salary_text,
                description=desc,
                role_track="FullStack",
                search_pool="REMOTEOK-GLOBAL",
                dedupe_key=dedupe,
                company_url="",
                company_url_direct="",
                skills=", ".join(tags[:12]),
            )
        )
        if len(jobs) >= max_jobs:
            break
    return jobs


def discover_github_agency_orgs(
    *,
    queries: tuple[str, ...] = (
        "nextjs agency in:description archived:false",
        "nestjs agency OR studio in:description archived:false",
        "react typescript studio in:description archived:false",
    ),
    per_query: int = 12,
    timeout: float = 6.0,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Discover real GitHub Organizations shipping Next.js/NestJS/TypeScript with corporate domains."""
    sess = session or requests.Session()
    seen_logins: set[str] = set()
    found: list[dict[str, Any]] = []

    for q in queries:
        try:
            r = sess.get(
                _GITHUB_REPO_SEARCH_URL,
                params={"q": q, "per_page": per_query, "sort": "updated"},
                headers=_UA,
                timeout=timeout,
            )
            if r.status_code != 200:
                log.warning("GitHub search HTTP %s for %r", r.status_code, q)
                if r.status_code in (403, 429):
                    break
                continue
            items = r.json().get("items") or []
        except Exception as exc:  # noqa: BLE001
            log.warning("GitHub search failed for %r: %s", q, exc)
            continue

        for it in items:
            owner = it.get("owner") or {}
            if owner.get("type") != "Organization":
                continue
            login = str(owner.get("login") or "").strip()
            if not login or login.lower() in seen_logins:
                continue
            seen_logins.add(login.lower())

            try:
                org_r = sess.get(_GITHUB_ORG_URL.format(login=login), headers=_UA, timeout=timeout)
                if org_r.status_code != 200:
                    continue
                org = org_r.json()
            except Exception:  # noqa: BLE001
                continue

            blog = str(org.get("blog") or it.get("homepage") or "").strip()
            if not blog:
                continue
            if not blog.startswith(("http://", "https://")):
                blog = f"https://{blog}"
            dom = _clean_domain(urlparse(blog).netloc)
            if not _is_clean_corporate_domain(dom):
                continue
            name = str(org.get("name") or login).strip()
            if _is_mnc(name):
                continue
            email = str(org.get("email") or "").strip().lower()
            loc = str(org.get("location") or "Global Remote").strip() or "Global Remote"
            found.append({
                "name": name,
                "slug": re.sub(r"[^a-z0-9]+", "-", login.lower()).strip("-"),
                "website": blog,
                "domain": dom,
                "careers_url": blog,
                "country": loc,
                "region_currency": "USD / EUR / GBP",
                "primary_email": email if "@" in email else "",
                "email_source": "SITE_CONTACT_EXTRACTED" if "@" in email else "NONE",
                "why_good_fit": f"Active GitHub org ({login}) shipping modern TypeScript/Next.js/NestJS code",
                "source_url": str(org.get("html_url") or ""),
            })
    return found


def run_massive_discovery(
    store: JobStore,
    *,
    max_remoteintech: int = 120,
    include_remoteok: bool = True,
    include_github_orgs: bool = True,
    boards_path: Path | None = None,
) -> tuple[list[RawJob], dict[str, Any]]:
    """Run all keyless large-scale discovery indexes and expand `agencies` + `discovered_ats_boards.json`."""
    target_boards_path = boards_path or (DATA_DIR / "discovered_ats_boards.json")
    existing_rows = store.conn.execute("SELECT slug, domain FROM agencies").fetchall()
    existing_slugs = {(r[0] or "").strip().lower() for r in existing_rows if r[0]}
    existing_doms = {(r[1] or "").strip().lower() for r in existing_rows if r[1]}

    ri_entries, ri_total = fetch_remoteintech_companies(
        existing_slugs=existing_slugs,
        existing_domains=existing_doms,
        max_fetch=max_remoteintech,
    )
    gh_entries = discover_github_agency_orgs() if include_github_orgs else []

    all_new_agencies = []
    seen_doms = set(existing_doms)
    for entry in [*gh_entries, *ri_entries]:
        dom = entry["domain"]
        if dom in seen_doms:
            continue
        seen_doms.add(dom)
        all_new_agencies.append(entry)

    discovered_boards: list[dict[str, str]] = []
    inserted_agencies = 0
    for entry in all_new_agencies:
        careers_url = str(entry.get("careers_url") or "")
        plat, slug = extract_ats_slug(careers_url)
        if plat and slug:
            entry["ats_hint"] = plat
            entry["ats_slug"] = slug
            discovered_boards.append({
                "platform": plat,
                "slug": slug,
                "source": f"massive:{entry.get('name', '')}",
            })
        store.upsert_agency(entry)
        inserted_agencies += 1

    boards_added = 0
    if discovered_boards:
        boards_added = register_discovered_boards(discovered_boards, target_boards_path)

    remoteok_jobs = fetch_remoteok_jobs() if include_remoteok else []
    stats = {
        "remoteintech_repo_total": ri_total,
        "remoteintech_new": len(ri_entries),
        "github_orgs_new": len(gh_entries),
        "agencies_inserted": inserted_agencies,
        "ats_boards_discovered": len(discovered_boards),
        "ats_boards_new_registered": boards_added,
        "remoteok_jobs_matched": len(remoteok_jobs),
        "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return remoteok_jobs, stats
