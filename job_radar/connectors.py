"""Rate-limit-safe native two-stage connectors for Hirist, Instahyre, and Wellfound."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Any

from bs4 import BeautifulSoup
from curl_cffi import requests as cf_requests

from job_radar.config import (
    LINKEDIN_DETAIL_JITTER_SEC,
    NAUKRI_DETAIL_JITTER_SEC,
    RETRY_BACKOFF_BASE_SEC,
    RunConfig,
)
from job_radar.linkedin_connector import (
    close_linkedin_clients,
    fetch_linkedin_detail,
    is_linkedin_blocked,
    open_linkedin_client,
    scrape_linkedin_cell,
)
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key, extract_board_job_id

log = logging.getLogger(__name__)

_HIRIST_HEADERS = {
    "Origin": "https://www.hirist.com",
    "Referer": "https://www.hirist.com/",
    "version": "2",
}
_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)
_CHALLENGE_MARKERS = ("just a moment", "cf-challenge", "verify you are human")


def _html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()


def _epoch_to_date_str(epoch_val: int | float | None) -> str:
    if not epoch_val:
        return ""
    sec = float(epoch_val)
    if sec > 1e12:
        sec /= 1000.0
    if sec <= 0:
        return ""
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%d")


def _is_challenge_response(status_code: int, text: str) -> bool:
    if status_code in (403, 406):
        return True
    low = (text or "")[:4000].lower()
    return any(marker in low for marker in _CHALLENGE_MARKERS)


def _build_session(config: RunConfig) -> cf_requests.Session:
    session = cf_requests.Session(impersonate="chrome")
    if config.proxies:
        proxy = random.choice(config.proxies)
        session.proxies = {"http": proxy, "https": proxy}
    return session


def _safe_get(
    session: cf_requests.Session,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    max_retries: int = 1,
) -> tuple[cf_requests.Response | None, str | None]:
    """Perform GET with polite retry only on 429/5xx and immediate abort on 403/Turnstile."""
    for attempt in range(max_retries + 1):
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
        except Exception as exc:
            if attempt < max_retries:
                time.sleep(RETRY_BACKOFF_BASE_SEC * (2**attempt))
                continue
            return None, f"{type(exc).__name__}: {exc}"

        if _is_challenge_response(resp.status_code, resp.text):
            return None, f"Challenge/Blocked HTTP {resp.status_code}"
        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt < max_retries:
                time.sleep(RETRY_BACKOFF_BASE_SEC * (2**attempt) + random.uniform(0.5, 1.5))
                continue
            return None, f"HTTP {resp.status_code}"
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code}"
        return resp, None
    return None, "Exhausted retries"


def parse_hirist_search_payload(
    payload: dict[str, Any],
    search_pool: str,
    role_track: str,
    *,
    hours_old: int | None = None,
    now_epoch: float | None = None,
) -> tuple[list[RawJob], bool]:
    """Parse Hirist `/job/search` JSON into Stage-1 RawJob items; returns (jobs, hit_old_cutoff)."""
    rows = payload.get("data") or []
    now_ts = time.time() if now_epoch is None else now_epoch
    cutoff_ts = now_ts - (hours_old * 3600) if hours_old else None
    jobs: list[RawJob] = []
    hit_old_cutoff = False

    for item in rows:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        title = str(item.get("title") or "").strip()
        if not raw_id or not title:
            continue

        created_ms = item.get("createdTimeMs") or item.get("createdTime")
        if cutoff_ts and created_ms:
            created_sec = float(created_ms) / 1000.0 if float(created_ms) > 1e12 else float(created_ms)
            if created_sec < cutoff_ts:
                hit_old_cutoff = True
                continue

        comp_data = item.get("companyData") or {}
        company = str(comp_data.get("companyName") or item.get("companyName") or "").strip()
        locs = [str(loc.get("name") or "").strip() for loc in (item.get("locations") or []) if isinstance(loc, dict)]
        locs = [loc for loc in locs if loc]
        is_remote = bool(item.get("workFromHome"))
        if is_remote and not any("remote" in loc.lower() or "work from home" in loc.lower() for loc in locs):
            locs.append("Work From Home")
        location = ", ".join(locs) if locs else ("Work From Home" if is_remote else "India")

        exp_min, exp_max = item.get("min"), item.get("max")
        exp_range = ""
        if exp_min is not None and exp_max is not None:
            exp_range = f"{exp_min}-{exp_max} years"
        elif exp_min is not None:
            exp_range = f"{exp_min}+ years"

        salary_text = ""
        hide_sal = item.get("hideSal")
        min_sal, max_sal = item.get("minSal"), item.get("maxSal")
        if not hide_sal and (min_sal or max_sal):
            lo = f"{int(float(min_sal) * 100_000):,}" if min_sal else "?"
            hi = f"{int(float(max_sal) * 100_000):,}" if max_sal else "?"
            salary_text = f"INR {lo}-{hi} yearly"

        skills = [str(tag.get("name") or "").strip() for tag in (item.get("tags") or []) if isinstance(tag, dict)]
        skills = [s for s in skills if s]

        job_url = str(item.get("jobDetailUrl") or f"https://www.hirist.com/j/{raw_id}").strip()
        direct_url = str(item.get("applyUrl") or "").strip()
        creator_domain = str(item.get("creatorDomainName") or "").strip()
        company_url_direct = f"https://{creator_domain}" if creator_domain and "." in creator_domain else ""

        jobs.append(
            RawJob(
                site="hirist",
                board_job_id=f"hirist:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted=_epoch_to_date_str(created_ms),
                job_url=job_url,
                job_url_direct=direct_url,
                company_url="",
                company_url_direct=company_url_direct,
                description="",
                salary_text=salary_text,
                experience_range=exp_range,
                skills=skills,
                search_pool=search_pool,
                role_track=role_track,
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
            )
        )
    return jobs, hit_old_cutoff


def parse_hirist_detail_payload(payload: dict[str, Any]) -> str:
    """Extract clean plain-text JD from Hirist `/job/detail?jobcode=` JSON."""
    data = payload.get("data") or {}
    raw_html = str(data.get("introText") or data.get("description") or "")
    return _html_to_text(raw_html)


def parse_instahyre_search_payload(
    payload: dict[str, Any],
    search_pool: str,
    role_track: str,
) -> list[RawJob]:
    """Parse Instahyre `/api/v1/candidate_opportunities/job_search/` JSON into Stage-1 RawJobs."""
    jobs: list[RawJob] = []
    for item in payload.get("objects") or []:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        title = str(item.get("title") or "").strip()
        if not raw_id or not title:
            continue
        employer = item.get("employer") or {}
        company = str(employer.get("company_name") or "").strip()
        location = str(item.get("locations") or "").strip() or "India"
        is_remote = "work from home" in location.lower() or "remote" in location.lower()
        pub_url = str(item.get("public_url") or "").strip()
        if pub_url and not pub_url.startswith("http"):
            pub_url = f"https://www.instahyre.com{pub_url}"
        direct_url = str(item.get("sourced_apply_url") or "").strip()
        website_url = str(employer.get("website_url") or "").strip()

        exp_min, exp_max = item.get("workexp_min"), item.get("workexp_max")
        exp_range = ""
        if exp_min is not None and exp_max is not None:
            exp_range = f"{exp_min}-{exp_max} years"
        elif exp_min is not None:
            exp_range = f"{exp_min}+ years"

        skills = [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()]
        jobs.append(
            RawJob(
                site="instahyre",
                board_job_id=f"instahyre:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted="",
                job_url=pub_url,
                job_url_direct=direct_url,
                company_url="",
                company_url_direct=website_url,
                description="",
                salary_text="",
                experience_range=exp_range,
                skills=skills,
                search_pool=search_pool,
                role_track=role_track,
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
            )
        )
    return jobs


def parse_instahyre_detail_html(html: str) -> dict[str, str]:
    """Extract description, date_posted, and experience_range from Instahyre public job HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    description = ""
    date_posted = ""
    exp_range = ""

    for tag in soup.find_all("script", type="application/ld+json"):
        if not tag.string:
            continue
        try:
            data = json.loads(tag.string)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for entry in items:
            if not isinstance(entry, dict) or entry.get("@type") != "JobPosting":
                continue
            description = _html_to_text(str(entry.get("description") or ""))
            date_posted = str(entry.get("datePosted") or "")[:10]
            exp_req = entry.get("experienceRequirements") or {}
            if isinstance(exp_req, dict) and exp_req.get("monthsOfExperience"):
                yrs = round(float(exp_req["monthsOfExperience"]) / 12.0, 1)
                exp_range = f"{int(yrs) if yrs.is_integer() else yrs}+ years"
            break
        if description:
            break

    if not description:
        desc_el = soup.select_one("#job-description, .job-description, .opportunity-description")
        if desc_el:
            description = _html_to_text(str(desc_el))

    return {"description": description, "date_posted": date_posted, "experience_range": exp_range}


def parse_wellfound_ssr_html(
    html: str,
    search_pool: str,
    role_track: str,
    *,
    hours_old: int | None = None,
    now_epoch: float | None = None,
) -> list[RawJob]:
    """Parse Wellfound role SSR `__NEXT_DATA__` Apollo cache into Stage-1 RawJobs."""
    match = _NEXT_DATA_RE.search(html or "")
    if not match:
        return []
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []

    apollo = data.get("props", {}).get("pageProps", {}).get("apolloState", {}).get("data", {})
    if not isinstance(apollo, dict):
        return []

    # Map JobListingSearchResult:<id> back to its owning StartupResult record.
    startup_by_job_ref: dict[str, dict[str, Any]] = {}
    for key, val in apollo.items():
        if not key.startswith("StartupResult:") or not isinstance(val, dict):
            continue
        for ref_list_key in ("highlightedJobListings", "jobListings"):
            for ref in val.get(ref_list_key) or []:
                if isinstance(ref, dict) and "__ref" in ref:
                    startup_by_job_ref[str(ref["__ref"])] = val

    cutoff_ts = (now_epoch if now_epoch is not None else time.time()) - (hours_old * 3600) if hours_old else None
    jobs: list[RawJob] = []
    for key, item in apollo.items():
        if not key.startswith("JobListingSearchResult:") or not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        title = str(item.get("title") or "").strip()
        slug = str(item.get("slug") or "").strip()
        if not raw_id or not title:
            continue
        live_ts = item.get("liveStartAt")
        if cutoff_ts and live_ts:
            sec = float(live_ts) / 1000.0 if float(live_ts) > 1e12 else float(live_ts)
            if sec < cutoff_ts:
                continue

        startup = startup_by_job_ref.get(key, {})
        company = str(startup.get("name") or "").strip()
        comp_slug = str(startup.get("slug") or "").strip()
        wf_company_url = f"https://wellfound.com/company/{comp_slug}" if comp_slug else ""
        wf_direct_site = str(startup.get("companyUrl") or startup.get("websiteUrl") or "").strip()
        locs = [str(x).strip() for x in (item.get("locationNames") or []) if str(x).strip()]
        is_remote = bool(item.get("remote"))
        location = ", ".join(locs) if locs else ("Remote India" if is_remote else "India")
        if is_remote and "remote" not in location.lower():
            location = f"{location} (Remote)"

        exp_min, exp_max = item.get("yearsExperienceMin"), item.get("yearsExperienceMax")
        exp_range = ""
        if exp_min is not None and exp_max is not None:
            exp_range = f"{exp_min}-{exp_max} years"
        elif exp_min is not None:
            exp_range = f"{exp_min}+ years"

        job_url = f"https://wellfound.com/jobs/{raw_id}-{slug}" if slug else f"https://wellfound.com/jobs/{raw_id}"
        comp_str = str(item.get("compensation") or "").strip()
        date_posted = _epoch_to_date_str(item.get("liveStartAt"))
        board_id = extract_board_job_id("wellfound", job_url, str(raw_id))

        jobs.append(
            RawJob(
                site="wellfound",
                board_job_id=board_id,
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted=date_posted,
                job_url=job_url,
                job_url_direct="",
                company_url=wf_company_url,
                company_url_direct=wf_direct_site,
                description="",
                salary_text=comp_str,
                experience_range=exp_range,
                skills=[],
                search_pool=search_pool,
                role_track=role_track,
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
            )
        )
    return jobs


def parse_wellfound_detail_html(html: str) -> str:
    """Extract clean JD text from a Wellfound job detail page."""
    soup = BeautifulSoup(html or "", "html.parser")
    el = soup.select_one('[class*="description"]')
    if el:
        text = _html_to_text(str(el))
        if len(text) >= 120:
            return text
    for h in soup.find_all(["h2", "h3", "div"]):
        if h.get_text(strip=True).lower() == "about the job" and h.parent:
            return _html_to_text(str(h.parent))
    return ""


def _scrape_hirist_cell(session: cf_requests.Session, cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    from urllib.parse import quote_plus

    wanted = int(cell.get("results_wanted", 100))
    term = str(cell["search_term"])
    collected: list[RawJob] = []
    errors: dict[str, str] = {}
    page = 0

    # Hirist sorts by relevance, not recency: an old posting on page 0 must NOT
    # stop pagination (fresh jobs can appear on later pages). The parser
    # already drops per-item stale rows via the hours_old cutoff, so we page
    # until hasMore is exhausted, the wanted count is met, or the page cap /
    # an empty page ends the cell. Page cap raised 4 -> 12 (2026-12-18 audit:
    # 25 harvested vs 1100 wanted, median 2/cell, because of the old break).
    while len(collected) < wanted and page < 12:
        if page > 0:
            time.sleep(random.uniform(1.4, 2.6))
        url = f"https://gladiator.hirist.com/job/search?query={quote_plus(term)}&page={page}"
        resp, err = _safe_get(session, url, headers=_HIRIST_HEADERS)
        if err or resp is None:
            if err:
                errors["hirist"] = err
            break
        try:
            payload = resp.json()
        except Exception as exc:
            errors["hirist"] = f"JSONError: {exc}"
            break

        batch, _hit_old = parse_hirist_search_payload(
            payload,
            cell["search_pool"],
            cell["role_track"],
            hours_old=config.hours_old,
        )
        collected.extend(batch)
        if not payload.get("hasMore") or not payload.get("data"):
            break
        page += 1

    return collected[:wanted], errors


def _scrape_instahyre_cell(session: cf_requests.Session, cell: dict[str, Any]) -> tuple[list[RawJob], dict[str, str]]:
    from urllib.parse import quote_plus

    wanted = int(cell.get("results_wanted", 70))
    skill = str(cell["search_term"])
    collected: list[RawJob] = []
    errors: dict[str, str] = {}
    offset = 0

    # Offset cap must scale with `wanted` (was hard-coded 140, silently
    # truncating every cell once wanted rose above it); 280 is a safety bound.
    while len(collected) < wanted and offset < max(wanted, 140) + 70:
        if offset > 0:
            time.sleep(random.uniform(1.4, 2.8))
        url = (
            "https://www.instahyre.com/api/v1/candidate_opportunities/job_search/"
            f"?skills={quote_plus(skill)}&offset={offset}"
        )
        resp, err = _safe_get(session, url)
        if err or resp is None:
            if err:
                errors["instahyre"] = err
            break
        try:
            payload = resp.json()
        except Exception as exc:
            errors["instahyre"] = f"JSONError: {exc}"
            break

        batch = parse_instahyre_search_payload(payload, cell["search_pool"], cell["role_track"])
        if not batch:
            break
        collected.extend(batch)
        if not (payload.get("meta") or {}).get("next"):
            break
        offset += len(payload.get("objects") or []) or 35

    return collected[:wanted], errors


def _scrape_wellfound_cell(session: cf_requests.Session, cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    wanted = int(cell.get("results_wanted", 45))
    role_slug = str(cell["search_term"])
    collected: list[RawJob] = []
    errors: dict[str, str] = {}
    # Respect caller's hours_old window (min 24h, max 336h/14d) instead of always hammering 14d pages.
    wf_hours_cap = max(24, min(336, config.hours_old))
    page = 1
    seen_ids: set[str] = set()

    # Was capped at 2 pages (~10-18 listings/page) so a 70-wanted cell could
    # never fill. Page up to 6, stopping early when a page adds no new IDs
    # (Wellfound SSR can repeat listings across pages).
    while len(collected) < wanted and page <= 6:
        if page > 1:
            time.sleep(random.uniform(2.5, 4.2))
        suffix = "" if page == 1 else f"?page={page}"
        url = f"https://wellfound.com/role/l/{role_slug}/india{suffix}"
        resp, err = _safe_get(session, url)
        if err or resp is None:
            if err:
                errors["wellfound"] = err
            break
        batch = parse_wellfound_ssr_html(
            resp.text,
            cell["search_pool"],
            cell["role_track"],
            hours_old=wf_hours_cap,
        )
        if not batch:
            break
        fresh = [job for job in batch if job.board_job_id not in seen_ids]
        if not fresh:
            break
        seen_ids.update(job.board_job_id for job in fresh)
        collected.extend(fresh)
        page += 1

    return collected[:wanted], errors


def scrape_connector_cell(cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    """Run one Stage-1 scrape cell for `hirist`, `instahyre`, `wellfound`, or `linkedin`."""
    site = cell["site"]
    if site == "linkedin":
        return scrape_linkedin_cell(cell, config)
    session = _build_session(config)
    try:
        if site == "hirist":
            return _scrape_hirist_cell(session, cell, config)
        if site == "instahyre":
            return _scrape_instahyre_cell(session, cell)
        if site == "wellfound":
            return _scrape_wellfound_cell(session, cell, config)
        return [], {site: f"Unknown connector site: {site}"}
    finally:
        session.close()


def fetch_connector_details_for_survivors(jobs: list[RawJob], config: RunConfig) -> dict[str, int]:
    """Stage 2: fetch full JD text only for deduped, Stage-1-passing connector survivors."""
    counts = {"hirist": 0, "instahyre": 0, "wellfound": 0, "linkedin": 0}
    targets = [j for j in jobs if j.site in counts and not j.description]
    if not targets:
        return counts

    session = _build_session(config)
    linkedin_client = None
    blocked_sites: set[str] = set()
    try:
        for idx, job in enumerate(targets):
            if job.site in blocked_sites:
                continue
            if job.site == "linkedin" and is_linkedin_blocked():
                blocked_sites.add("linkedin")
                continue
            if idx > 0 and job.site != "linkedin":
                # LinkedIn guest requests already pace themselves inside
                # `_navigate_guest_page`; don't double-sleep.
                lo, hi = (2.5, 4.2) if job.site == "wellfound" else NAUKRI_DETAIL_JITTER_SEC
                time.sleep(random.uniform(lo, hi))

            if job.site == "hirist":
                raw_id = job.board_job_id.split(":", 1)[1] if ":" in job.board_job_id else ""
                if not raw_id:
                    continue
                resp, err = _safe_get(
                    session,
                    f"https://gladiator.hirist.com/job/detail?jobcode={raw_id}",
                    headers=_HIRIST_HEADERS,
                )
                if err or resp is None:
                    if err and "Challenge/Blocked" in err:
                        blocked_sites.add("hirist")
                    continue
                try:
                    desc = parse_hirist_detail_payload(resp.json())
                except Exception:
                    continue
                if desc:
                    job.description = desc
                    counts["hirist"] += 1

            elif job.site == "instahyre":
                if not job.job_url:
                    continue
                resp, err = _safe_get(session, job.job_url)
                if err or resp is None:
                    if err and "Challenge/Blocked" in err:
                        blocked_sites.add("instahyre")
                    continue
                info = parse_instahyre_detail_html(resp.text)
                if info["description"]:
                    job.description = info["description"]
                    counts["instahyre"] += 1
                if info["date_posted"] and not job.date_posted:
                    job.date_posted = info["date_posted"]
                if info["experience_range"] and not job.experience_range:
                    job.experience_range = info["experience_range"]

            elif job.site == "wellfound":
                if not job.job_url:
                    continue
                resp, err = _safe_get(session, job.job_url)
                if err or resp is None:
                    if err and "Challenge/Blocked" in err:
                        log.warning("Wellfound returned challenge on detail; stopping remaining Wellfound details.")
                        blocked_sites.add("wellfound")
                    continue
                desc = parse_wellfound_detail_html(resp.text)
                if desc:
                    job.description = desc
                    counts["wellfound"] += 1

            elif job.site == "linkedin":
                if linkedin_client is None:
                    linkedin_client = open_linkedin_client(config)
                if fetch_linkedin_detail(linkedin_client, job, config):
                    counts["linkedin"] += 1
                if is_linkedin_blocked():
                    blocked_sites.add("linkedin")

            log.info("Connector detail [%d/%d] %s -> %d chars", idx + 1, len(targets), job.board_job_id, len(job.description))
    finally:
        session.close()
        if linkedin_client is not None:
            close_linkedin_clients()

    return counts
