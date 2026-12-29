"""Zero-ban international remote & ATS JSON/RSS connectors for Job Radar v2.

Covers:
- Himalayas public API (`https://himalayas.app/jobs/api/search`)
- Jobicy public API (`https://jobicy.com/api/v2/remote-jobs` with `/api/jobs` fallback)
- Remotive public API (`https://remotive.com/api/remote-jobs`)
- Arbeitnow public API (`https://www.arbeitnow.com/api/job-board-api`)
- We Work Remotely RSS feeds (`weworkremotely.com/categories/*.rss`)
- Hacker News "Ask HN: Who is hiring?" via Algolia API (monthly thread, 35-day window)
- Public ATS JSON boards (Greenhouse, Lever, Ashby, Workable, SmartRecruiters)
- Wellfound Global Remote SSR (`wellfound.com/role/r/<slug>`)
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from curl_cffi import requests as cf_requests

from job_radar.config import (
    ATS_SEED_BOARDS,
    HIMALAYAS_QUERIES,
    WELLFOUND_GLOBAL_SLUGS,
    WWR_RSS_FEEDS,
    RunConfig,
)
from job_radar.connectors import parse_wellfound_ssr_html
from job_radar.models import RawJob
from job_radar.storage import JobStore, build_dedupe_key

log = logging.getLogger(__name__)

_TAG_FILTER_RE = re.compile(
    r"\b(react|next\.?js|nextjs|typescript|node\.?js|nodejs|nestjs|express|full[\s-]*stack|"
    r"frontend|front[\s-]*end|backend|back[\s-]*end|software\s+engineer|product\s+engineer|"
    r"founding\s+engineer|ai\s+engineer|applied\s+ai|llm|rag|mern|javascript)\b",
    re.IGNORECASE,
)


def _html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()


def _epoch_to_date(val: Any) -> str:
    if not val:
        return ""
    try:
        num = float(val)
        if num > 1e12:
            num /= 1000.0
        if num <= 0:
            return ""
        return datetime.fromtimestamp(num, tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return str(val)[:10]


def _iso_or_rfc_to_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        return parsedate_to_datetime(s).astimezone(timezone.utc).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return ""


def _build_session(config: RunConfig) -> cf_requests.Session:
    sess = cf_requests.Session(impersonate="chrome")
    if config.proxies:
        p = random.choice(config.proxies)
        sess.proxies = {"http": p, "https": p}
    return sess


def _is_relevant_title_or_text(title: str, extra: str = "") -> bool:
    return bool(_TAG_FILTER_RE.search(title or "")) or bool(_TAG_FILTER_RE.search((extra or "")[:400]))


def _infer_role_track(title: str) -> str:
    low = (title or "").lower()
    if any(k in low for k in ("applied ai", "agentic", "llm", "rag", "ai engineer", "genai")):
        return "AI (FullStack)"
    if any(k in low for k in ("frontend", "front-end", "front end", "react", "next.js", "ui ")):
        if not any(b in low for b in ("full stack", "full-stack", "fullstack", "node", "backend")):
            return "Frontend"
    if any(k in low for k in ("backend", "back-end", "back end", "node.js", "nestjs")):
        if not any(f in low for f in ("full stack", "full-stack", "fullstack", "react", "frontend")):
            return "Backend"
    return "FullStack"


def _safe_json_get(sess: cf_requests.Session, url: str, timeout: int = 18) -> tuple[Any | None, str | None]:
    try:
        resp = sess.get(url, timeout=timeout, headers={"Accept": "application/json"})
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    try:
        return resp.json(), None
    except Exception as exc:  # noqa: BLE001
        return None, f"JSONError: {exc}"


# ---------------------------------------------------------------------------
# Public Remote Job Board APIs
# ---------------------------------------------------------------------------

def parse_himalayas_payload(payload: dict[str, Any], pool: str) -> list[RawJob]:
    jobs: list[RawJob] = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("companyName") or "").strip()
        url = str(item.get("applicationLink") or item.get("guid") or "").strip()
        if not title or not url:
            continue
        desc = _html_to_text(str(item.get("description") or item.get("excerpt") or ""))
        locs = [str(x).strip() for x in (item.get("locationRestrictions") or []) if str(x).strip()]
        location = (", ".join(locs) + " (Remote)") if locs else "Worldwide Remote"
        min_s, max_s = item.get("minSalary"), item.get("maxSalary")
        curr = str(item.get("currency") or "USD").strip().upper()
        sal_text = ""
        if min_s or max_s:
            lo = f"{int(float(min_s)):,}" if min_s else "?"
            hi = f"{int(float(max_s)):,}" if max_s else "?"
            sal_text = f"{curr} {lo}-{hi} yearly"
        raw_id = str(item.get("guid") or item.get("slug") or url).rsplit("/", 1)[-1][:80]
        date_posted = _epoch_to_date(item.get("pubDate"))
        jobs.append(
            RawJob(
                site="himalayas",
                board_job_id=f"himalayas:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=True,
                date_posted=date_posted,
                job_url=url,
                job_url_direct=url,
                company_url=str(item.get("companySlug") and f"https://himalayas.app/companies/{item['companySlug']}" or ""),
                company_url_direct="",
                description=desc,
                salary_text=sal_text,
                currency=curr,
                skills=[str(x) for x in (item.get("categories") or [])[:8]],
                search_pool=pool,
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, location, True),
                market="intl_remote",
                country="" if not locs else locs[0],
                source_priority=3,
            )
        )
    return jobs


def scrape_himalayas(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    out: list[RawJob] = []
    seen: set[str] = set()
    errs: dict[str, str] = {}
    for q in HIMALAYAS_QUERIES:
        url = f"https://himalayas.app/jobs/api/search?q={quote_plus(q)}&limit=50"
        data, err = _safe_json_get(sess, url)
        if err or not isinstance(data, dict):
            # Fallback to unfiltered feed once if /search errors
            if q == HIMALAYAS_QUERIES[0]:
                fb, fb_err = _safe_json_get(sess, "https://himalayas.app/jobs/api?limit=50")
                if isinstance(fb, dict):
                    for j in parse_himalayas_payload(fb, "HIM-FEED"):
                        if _is_relevant_title_or_text(j.title, j.description) and j.board_job_id not in seen:
                            seen.add(j.board_job_id)
                            out.append(j)
                elif fb_err:
                    errs["himalayas"] = fb_err
            elif err:
                errs["himalayas"] = err
            continue
        for j in parse_himalayas_payload(data, f"HIM-{q[:10].upper().replace(' ', '')}"):
            if j.board_job_id not in seen:
                seen.add(j.board_job_id)
                out.append(j)
        time.sleep(random.uniform(0.5, 1.0))
    return out, errs


def parse_jobicy_payload(payload: dict[str, Any]) -> list[RawJob]:
    jobs: list[RawJob] = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("jobTitle") or item.get("title") or "").strip()
        company = str(item.get("companyName") or item.get("company") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        if not _is_relevant_title_or_text(title, str(item.get("jobExcerpt") or "")):
            continue
        geo = str(item.get("jobGeo") or "Worldwide").strip()
        location = geo if "remote" in geo.lower() else f"{geo} (Remote)"
        min_s, max_s = item.get("annualSalaryMin"), item.get("annualSalaryMax")
        curr = str(item.get("salaryCurrency") or "USD").strip().upper()
        sal_text = ""
        if min_s or max_s:
            sal_text = f"{curr} {min_s or '?'}-{max_s or '?'} yearly"
        raw_id = str(item.get("id") or url.rsplit("/", 1)[-1])
        desc = _html_to_text(str(item.get("jobDescription") or item.get("jobExcerpt") or ""))
        jobs.append(
            RawJob(
                site="jobicy",
                board_job_id=f"jobicy:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=True,
                date_posted=_iso_or_rfc_to_date(item.get("pubDate")),
                job_url=url,
                job_url_direct=url,
                company_url="",
                company_url_direct="",
                description=desc,
                salary_text=sal_text,
                currency=curr,
                search_pool="JOBICY-ENG",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, location, True),
                market="intl_remote",
                country=geo,
                source_priority=3,
            )
        )
    return jobs


def scrape_jobicy(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    urls = [
        "https://jobicy.com/api/v2/remote-jobs?count=100&industry=engineering",
        "https://jobicy.com/api/jobs?count=100&industry=engineering",
    ]
    last_err = ""
    for url in urls:
        data, err = _safe_json_get(sess, url)
        if isinstance(data, dict) and data.get("jobs"):
            return parse_jobicy_payload(data), {}
        if err:
            last_err = err
    return [], ({"jobicy": last_err} if last_err else {})


def parse_remotive_payload(payload: dict[str, Any]) -> list[RawJob]:
    jobs: list[RawJob] = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        if not _is_relevant_title_or_text(title, " ".join(item.get("tags") or [])):
            continue
        loc = str(item.get("candidate_required_location") or "Worldwide").strip()
        location = loc if "remote" in loc.lower() else f"{loc} (Remote)"
        raw_id = str(item.get("id") or url.rsplit("/", 1)[-1])
        jobs.append(
            RawJob(
                site="remotive",
                board_job_id=f"remotive:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=True,
                date_posted=_iso_or_rfc_to_date(item.get("publication_date")),
                job_url=url,
                job_url_direct=url,
                company_url="",
                company_url_direct="",
                description=_html_to_text(str(item.get("description") or "")),
                salary_text=str(item.get("salary") or "").strip(),
                skills=[str(x) for x in (item.get("tags") or [])[:10]],
                search_pool="REMOTIVE-DEV",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, location, True),
                market="intl_remote",
                country=loc,
                source_priority=3,
            )
        )
    return jobs


def scrape_remotive(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    data, err = _safe_json_get(sess, "https://remotive.com/api/remote-jobs?category=software-dev&limit=100")
    if err or not isinstance(data, dict):
        return [], ({"remotive": err or "empty"} if err else {})
    return parse_remotive_payload(data), {}


def parse_arbeitnow_payload(payload: dict[str, Any]) -> list[RawJob]:
    jobs: list[RawJob] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        tags = [str(x) for x in (item.get("tags") or [])]
        if not _is_relevant_title_or_text(title, " ".join(tags)):
            continue
        is_remote = bool(item.get("remote"))
        loc = str(item.get("location") or "Europe").strip()
        location = f"{loc} (Remote)" if is_remote and "remote" not in loc.lower() else loc
        # Only pull remote or visa-hinted roles from Arbeitnow to avoid pure local EU onsite spam
        desc = _html_to_text(str(item.get("description") or ""))
        if not is_remote and not re.search(r"visa|relocat|sponsorship", desc[:2500], re.I):
            continue
        slug = str(item.get("slug") or url.rsplit("/", 1)[-1])[:80]
        jobs.append(
            RawJob(
                site="arbeitnow",
                board_job_id=f"arbeitnow:{slug}",
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted=_epoch_to_date(item.get("created_at")),
                job_url=url,
                job_url_direct=url,
                company_url="",
                company_url_direct="",
                description=desc,
                salary_text="",
                currency="EUR",
                skills=tags[:10],
                search_pool="ARBEITNOW-EU",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
                market="intl_remote",
                country="EU",
                source_priority=2,
            )
        )
    return jobs


def scrape_arbeitnow(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    out: list[RawJob] = []
    errs: dict[str, str] = {}
    for page in range(1, 6):
        data, err = _safe_json_get(sess, f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        if err or not isinstance(data, dict):
            if err:
                errs["arbeitnow"] = err
            break
        batch = parse_arbeitnow_payload(data)
        out.extend(batch)
        if not (data.get("data") or []):
            break
        time.sleep(random.uniform(0.3, 0.6))
    return out, errs


def parse_wwr_rss(xml_text: str, role_track: str) -> list[RawJob]:
    jobs: list[RawJob] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    for item in root.findall("./channel/item"):
        raw_title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not raw_title or not link:
            continue
        if ": " in raw_title:
            company, title = raw_title.split(": ", 1)
        else:
            company, title = "Unknown", raw_title
        desc = _html_to_text(item.findtext("description") or "")
        region = (item.findtext("region") or "Worldwide Remote").strip()
        pub_date = _iso_or_rfc_to_date(item.findtext("pubDate"))
        raw_id = link.rstrip("/").rsplit("/", 1)[-1][:80]
        if not _is_relevant_title_or_text(title, desc):
            continue
        jobs.append(
            RawJob(
                site="wwr",
                board_job_id=f"wwr:{raw_id}",
                title=title.strip(),
                company=company.strip(),
                location=region if "remote" in region.lower() else f"{region} (Remote)",
                is_remote=True,
                date_posted=pub_date,
                job_url=link,
                job_url_direct=link,
                company_url="",
                company_url_direct="",
                description=desc,
                salary_text="",
                search_pool=f"WWR-{role_track[:2].upper()}",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, region, True),
                market="intl_remote",
                country=region,
                source_priority=3,
            )
        )
    return jobs


def scrape_wwr(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    out: list[RawJob] = []
    seen: set[str] = set()
    errs: dict[str, str] = {}
    for track, url in WWR_RSS_FEEDS:
        try:
            resp = sess.get(url, timeout=18)
            if resp.status_code != 200:
                errs["wwr"] = f"HTTP {resp.status_code}"
                continue
            for j in parse_wwr_rss(resp.text, track):
                if j.board_job_id not in seen:
                    seen.add(j.board_job_id)
                    out.append(j)
        except Exception as exc:  # noqa: BLE001
            errs["wwr"] = f"{type(exc).__name__}: {exc}"
        time.sleep(random.uniform(0.4, 0.9))
    return out, errs


# ---------------------------------------------------------------------------
# Hacker News "Ask HN: Who is hiring?" (Algolia API)
# ---------------------------------------------------------------------------

_HN_LOC_OR_META_RE = re.compile(
    r"^(?:https?://|www\.|remote\b|hybrid\b|onsite\b|on-site\b|in[- ]person\b|worldwide\b|anywhere\b|"
    r"full[- ]?time\b|part[- ]?time\b|contract\b|equity\b|visa\b|relocat|"
    r"\$|£|€|usd\b|gbp\b|eur\b|cad\b|aud\b|sgd\b)",
    re.IGNORECASE,
)
_HN_ROLE_HINT_RE = re.compile(
    r"\b(engineer|developer|dev|architect|lead|founding|fullstack|full[- ]stack|frontend|front[- ]end|"
    r"backend|back[- ]end|programmer|designer|builder|ai|swe|sde|software)\b",
    re.IGNORECASE,
)
_HN_IS_HIRING_RE = re.compile(r"^\*?(.+?)\s+is\s+hiring[:\s-]+(.+?)\*?$", re.IGNORECASE)


def parse_hn_comment(comment: dict[str, Any], story_date: str) -> RawJob | None:
    raw_html = str(comment.get("text") or "")
    if not raw_html:
        return None
    text = _html_to_text(raw_html)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    header = lines[0]
    if "|" not in header:
        return None
    parts = [p.strip().strip("*").strip() for p in header.split("|") if p.strip()]
    if len(parts) < 2:
        return None

    company = parts[0][:80]
    title_from_p0 = ""
    hm = _HN_IS_HIRING_RE.match(parts[0])
    if hm:
        company = hm.group(1).strip().strip("*")[:80]
        title_from_p0 = hm.group(2).strip().strip("*")[:120]

    rest = " | ".join(parts[1:])
    if not re.search(r"\b(remote|worldwide|anywhere|visa|relocat|global)\b", header + " " + text[:600], re.I):
        return None
    if not _is_relevant_title_or_text(title_from_p0 + " " + rest, text[:800]):
        return None

    # Pick the first header segment that actually names a role instead of a URL, salary, or "REMOTE (UK)".
    title = ""
    for p in parts[1:]:
        if _HN_ROLE_HINT_RE.search(p) and not re.match(r"^(https?://|www\.)", p, re.I):
            title = p[:120]
            break
    if not title and title_from_p0:
        title = title_from_p0
    if not title:
        for p in parts[1:]:
            if not _HN_LOC_OR_META_RE.search(p):
                title = p[:120]
                break
    if not title:
        title = parts[1][:120]

    loc = next((p for p in parts[1:] if re.search(r"\b(remote|worldwide|anywhere|us|uk|eu|europe|london|berlin|nyc|sf|india)\b", p, re.I)), "Remote")
    url_m = re.search(r"https?://[^\s<>)\"']+", raw_html)
    direct_url = url_m.group(0).rstrip(".,)") if url_m else ""
    cid = str(comment.get("id") or "")
    if not cid:
        return None
    hn_url = f"https://news.ycombinator.com/item?id={cid}"
    return RawJob(
        site="hn",
        board_job_id=f"hn:{cid}",
        title=title,
        company=company,
        location=loc[:120],
        is_remote=bool(re.search(r"remote|anywhere|worldwide", f"{loc} {text[:300]}", re.I)),
        date_posted=_iso_or_rfc_to_date(comment.get("created_at")) or story_date,
        job_url=hn_url,
        job_url_direct=direct_url or hn_url,
        company_url="",
        company_url_direct=direct_url if direct_url and not any(b in direct_url for b in ("greenhouse.io", "lever.co", "ashbyhq.com", "ycombinator.com", "workatastartup.com")) else "",
        description=text[:4500],
        salary_text="",
        search_pool="HN-HIRING",
        role_track=_infer_role_track(title),
        dedupe_key=build_dedupe_key(title, company, loc, True),
        market="intl_remote",
        source_priority=3,
        max_age_override_days=35,  # Monthly thread stays live all month
    )


def scrape_hn_who_is_hiring(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    data, err = _safe_json_get(
        sess,
        "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=Who%20is%20hiring&hitsPerPage=3",
    )
    if err or not isinstance(data, dict):
        return [], {"hn": err or "empty"}
    hits = [h for h in (data.get("hits") or []) if "who is hiring" in str(h.get("title") or "").lower()]
    if not hits:
        return [], {}
    story = hits[0]
    story_id = story.get("objectID")
    story_date = _iso_or_rfc_to_date(story.get("created_at"))
    item_data, err2 = _safe_json_get(sess, f"https://hn.algolia.com/api/v1/items/{story_id}", timeout=25)
    if err2 or not isinstance(item_data, dict):
        return [], {"hn": err2 or "item fetch failed"}
    out: list[RawJob] = []
    for child in item_data.get("children") or []:
        if not isinstance(child, dict):
            continue
        parsed = parse_hn_comment(child, story_date)
        if parsed:
            out.append(parsed)
    return out, {}


# ---------------------------------------------------------------------------
# Public ATS JSON Poller (Greenhouse, Lever, Ashby, Workable, SmartRecruiters)
# ---------------------------------------------------------------------------

def _ats_jobs_from_board(sess: cf_requests.Session, board: dict[str, str]) -> tuple[list[RawJob], str | None]:
    company = board["company"]
    ats = board["ats"].lower().strip()
    slug = board["slug"].strip()
    ctype = board.get("company_type", "startup")
    market = "agency" if ctype == "agency" else "intl_remote"
    out: list[RawJob] = []

    if ats == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
        data, err = _safe_json_get(sess, url, timeout=14)
        if err or not isinstance(data, dict):
            return [], err
        for item in data.get("jobs") or []:
            title = str(item.get("title") or "").strip()
            if not _is_relevant_title_or_text(title):
                continue
            loc = str((item.get("location") or {}).get("name") or "").strip()
            desc = _html_to_text(str(item.get("content") or ""))
            jurl = str(item.get("absolute_url") or "").strip()
            is_rem = bool(re.search(r"remote|anywhere|worldwide|distributed", f"{loc} {title}", re.I))
            out.append(
                RawJob(
                    site="ats",
                    board_job_id=f"gh:{slug}:{item.get('id')}",
                    title=title,
                    company=company,
                    location=loc or ("Remote" if is_rem else "Global"),
                    is_remote=is_rem,
                    date_posted=_iso_or_rfc_to_date(item.get("updated_at") or item.get("first_published")),
                    job_url=jurl,
                    job_url_direct=jurl,
                    company_url="",
                    company_url_direct="",
                    description=desc,
                    salary_text="",
                    search_pool=f"ATS-GH-{slug[:12].upper()}",
                    role_track=_infer_role_track(title),
                    dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                    market=market,
                    source_priority=3,
                    max_age_override_days=60,
                )
            )
        return out, None

    if ats == "lever":
        url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
        data, err = _safe_json_get(sess, url, timeout=14)
        if err or not isinstance(data, list):
            return [], err
        for item in data:
            title = str(item.get("text") or "").strip()
            if not _is_relevant_title_or_text(title):
                continue
            cats = item.get("categories") or {}
            loc = str(cats.get("location") or "").strip()
            work_type = str(item.get("workplaceType") or "").lower()
            is_rem = work_type == "remote" or bool(re.search(r"remote|anywhere|worldwide", loc, re.I))
            desc = _html_to_text(str(item.get("description") or "")) + "\n" + str(item.get("descriptionPlain") or "")
            jurl = str(item.get("hostedUrl") or item.get("applyUrl") or "").strip()
            out.append(
                RawJob(
                    site="ats",
                    board_job_id=f"lever:{slug}:{item.get('id')}",
                    title=title,
                    company=company,
                    location=loc or ("Remote" if is_rem else "Global"),
                    is_remote=is_rem,
                    date_posted=_epoch_to_date(item.get("createdAt")),
                    job_url=jurl,
                    job_url_direct=jurl,
                    company_url="",
                    company_url_direct="",
                    description=desc.strip(),
                    salary_text="",
                    search_pool=f"ATS-LV-{slug[:12].upper()}",
                    role_track=_infer_role_track(title),
                    dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                    market=market,
                    source_priority=3,
                    max_age_override_days=60,
                )
            )
        return out, None

    if ats == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
        data, err = _safe_json_get(sess, url, timeout=14)
        if err or not isinstance(data, dict):
            return [], err
        for item in data.get("jobs") or []:
            title = str(item.get("title") or "").strip()
            if not _is_relevant_title_or_text(title):
                continue
            loc = str(item.get("location") or "").strip()
            is_rem = bool(item.get("isRemote")) or bool(re.search(r"remote|anywhere|worldwide", loc, re.I))
            desc = _html_to_text(str(item.get("descriptionHtml") or item.get("descriptionPlain") or ""))
            jurl = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
            comp = item.get("compensation") or {}
            sal_text = str(comp.get("compensationTierSummary") or "").strip() if isinstance(comp, dict) else ""
            out.append(
                RawJob(
                    site="ats",
                    board_job_id=f"ashby:{slug}:{item.get('id')}",
                    title=title,
                    company=company,
                    location=loc or ("Remote" if is_rem else "Global"),
                    is_remote=is_rem,
                    date_posted=_iso_or_rfc_to_date(item.get("publishedAt")),
                    job_url=jurl,
                    job_url_direct=jurl,
                    company_url="",
                    company_url_direct="",
                    description=desc,
                    salary_text=sal_text,
                    search_pool=f"ATS-AB-{slug[:12].upper()}",
                    role_track=_infer_role_track(title),
                    dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                    market=market,
                    source_priority=3,
                    max_age_override_days=60,
                )
            )
        return out, None

    if ats == "workable":
        url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
        data, err = _safe_json_get(sess, url, timeout=14)
        if err or not isinstance(data, dict):
            return [], err
        for item in data.get("jobs") or []:
            title = str(item.get("title") or "").strip()
            if not _is_relevant_title_or_text(title):
                continue
            loc = ", ".join(filter(None, [str(item.get("city") or ""), str(item.get("country") or "")]))
            is_rem = bool(item.get("telecommuting")) or "remote" in loc.lower()
            desc = _html_to_text(str(item.get("description") or ""))
            jurl = str(item.get("url") or item.get("application_url") or "").strip()
            out.append(
                RawJob(
                    site="ats",
                    board_job_id=f"wb:{slug}:{item.get('shortcode') or item.get('id')}",
                    title=title,
                    company=company,
                    location=f"{loc} (Remote)" if is_rem and loc and "remote" not in loc.lower() else (loc or "Remote"),
                    is_remote=is_rem,
                    date_posted=_iso_or_rfc_to_date(item.get("published_on")),
                    job_url=jurl,
                    job_url_direct=jurl,
                    company_url="",
                    company_url_direct="",
                    description=desc,
                    salary_text="",
                    search_pool=f"ATS-WB-{slug[:12].upper()}",
                    role_track=_infer_role_track(title),
                    dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                    market=market,
                    source_priority=3,
                )
            )
        return out, None

    if ats == "smartrecruiters":
        url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=50"
        data, err = _safe_json_get(sess, url, timeout=14)
        if err or not isinstance(data, dict):
            return [], err
        for item in data.get("content") or []:
            title = str(item.get("name") or "").strip()
            if not _is_relevant_title_or_text(title):
                continue
            loc_obj = item.get("location") or {}
            loc = ", ".join(filter(None, [str(loc_obj.get("city") or ""), str(loc_obj.get("country") or "")]))
            is_rem = bool(loc_obj.get("remote"))
            jurl = f"https://jobs.smartrecruiters.com/{slug}/{item.get('id')}"
            out.append(
                RawJob(
                    site="ats",
                    board_job_id=f"sr:{slug}:{item.get('id')}",
                    title=title,
                    company=company,
                    location=f"{loc} (Remote)" if is_rem and loc else (loc or "Remote"),
                    is_remote=is_rem,
                    date_posted=_iso_or_rfc_to_date(item.get("releasedDate")),
                    job_url=jurl,
                    job_url_direct=jurl,
                    company_url="",
                    company_url_direct="",
                    description="",
                    salary_text="",
                    search_pool=f"ATS-SR-{slug[:12].upper()}",
                    role_track=_infer_role_track(title),
                    dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                    market=market,
                    source_priority=3,
                )
            )
        return out, None

    return [], f"Unsupported ATS: {ats}"


def scrape_remoteok(sess: cf_requests.Session) -> tuple[list[RawJob], dict[str, str]]:
    """Direct RemoteOK public JSON API feed (zero ban)."""
    data, err = _safe_json_get(sess, "https://remoteok.com/api", timeout=20)
    if err or not isinstance(data, list):
        return [], ({"remoteok": err or "empty"} if err else {})
    out: list[RawJob] = []
    for item in data[1:]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("position") or item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        url = str(item.get("apply_url") or item.get("url") or "").strip()
        if not title or not url:
            continue
        tags = [str(x) for x in (item.get("tags") or []) if str(x).strip()]
        if not _is_relevant_title_or_text(title, " ".join(tags)):
            continue
        loc = str(item.get("location") or "Worldwide Remote").strip()
        if "remote" not in loc.lower():
            loc = f"{loc} (Remote)"
        min_s, max_s = item.get("salary_min"), item.get("salary_max")
        sal_text = f"USD {int(min_s):,}-{int(max_s):,} yearly" if (min_s or max_s) else ""
        rid = str(item.get("id") or url.rsplit("/", 1)[-1])
        desc = _html_to_text(str(item.get("description") or ""))
        out.append(
            RawJob(
                site="remoteok",
                board_job_id=f"remoteok:{rid}",
                title=title,
                company=company,
                location=loc,
                is_remote=True,
                date_posted=_iso_or_rfc_to_date(item.get("date")) or _epoch_to_date(item.get("epoch")),
                job_url=url,
                job_url_direct=url,
                company_url="",
                company_url_direct="",
                description=desc,
                salary_text=sal_text,
                currency="USD",
                skills=tags[:10],
                search_pool="REMOTEOK-DEV",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, loc, True),
                market="intl_remote",
                country=loc,
                source_priority=3,
            )
        )
    return out, {}


def scrape_ats_boards(sess: cf_requests.Session, db_path: Any = None) -> tuple[list[RawJob], dict[str, str]]:
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    boards: list[dict[str, str]] = [dict(b) for b in ATS_SEED_BOARDS]
    seen_slugs = {(b["ats"], b["slug"]) for b in boards}
    # Also load dynamically discovered ATS boards
    disc_path = Path(__file__).resolve().parent.parent / "data" / "discovered_ats_boards.json"
    if disc_path.exists():
        try:
            disc = json.loads(disc_path.read_text(encoding="utf-8"))
            for item in (disc if isinstance(disc, list) else disc.get("boards") or []):
                p = str(item.get("platform") or item.get("ats") or "").lower().strip()
                s = str(item.get("slug") or "").strip()
                co = str(item.get("company") or s).strip()
                if p in ("greenhouse", "lever", "ashby", "workable", "smartrecruiters") and s and (p, s) not in seen_slugs:
                    seen_slugs.add((p, s))
                    boards.append({"company": co, "ats": p, "slug": s, "company_type": "startup"})
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not load discovered_ats_boards.json: %s", exc)
    if db_path is not None:
        try:
            store = JobStore(db_path)
            try:
                rows = store.conn.execute(
                    "SELECT name, ats_hint, ats_slug FROM agencies WHERE ats_hint != '' AND ats_slug != ''"
                ).fetchall()
                for r in rows:
                    key = (str(r["ats_hint"]).lower(), str(r["ats_slug"]))
                    if key not in seen_slugs:
                        seen_slugs.add(key)
                        boards.append({"company": str(r["name"]), "ats": key[0], "slug": key[1], "company_type": "agency"})
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not load agency ATS slugs: %s", exc)

    def _poll(b: dict[str, str]) -> tuple[list[RawJob], str | None]:
        local_sess = cf_requests.Session(impersonate="chrome")
        try:
            return _ats_jobs_from_board(local_sess, b)
        finally:
            local_sess.close()

    out: list[RawJob] = []
    ok_boards = 0
    miss_boards = 0
    with ThreadPoolExecutor(max_workers=10) as ex:
        for jobs, err in ex.map(_poll, boards):
            if err:
                miss_boards += 1
                continue
            ok_boards += 1
            out.extend(jobs)
    errs = {"ats_404_or_skip": f"{miss_boards}/{len(boards)} boards skipped/404 ({ok_boards} ok)"} if miss_boards else {}
    return out, errs


# ---------------------------------------------------------------------------
# Wellfound Global Remote SSR
# ---------------------------------------------------------------------------

def scrape_wellfound_global(sess: cf_requests.Session, config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    out: list[RawJob] = []
    seen: set[str] = set()
    errs: dict[str, str] = {}
    wf_hours = max(24, min(336, config.hours_old))
    for q in WELLFOUND_GLOBAL_SLUGS:
        slug = str(q["search_term"])
        wanted = int(q["results_wanted"])
        role_track = str(q["role_track"])
        for page in range(1, 5):
            suffix = "" if page == 1 else f"?page={page}"
            url = f"https://wellfound.com/role/r/{slug}{suffix}"
            try:
                resp = sess.get(url, timeout=16)
                if resp.status_code in (403, 406):
                    errs["wellfound_global"] = f"HTTP {resp.status_code}"
                    return out, errs
                if resp.status_code != 200:
                    break
                batch = parse_wellfound_ssr_html(resp.text, f"WFG-{q['code']}", role_track, hours_old=wf_hours)
                if not batch:
                    break
                for j in batch:
                    if j.board_job_id in seen:
                        continue
                    j.site = "wellfound_global"
                    j.market = "intl_remote"
                    j.source_priority = 3
                    seen.add(j.board_job_id)
                    out.append(j)
                if len(batch) >= wanted:
                    break
            except Exception as exc:  # noqa: BLE001
                errs["wellfound_global"] = f"{type(exc).__name__}: {exc}"
                break
            time.sleep(random.uniform(1.8, 3.0))
    return out, errs


def run_intl_source(site: str, config: RunConfig, db_path: Any = None) -> tuple[list[RawJob], dict[str, str]]:
    sess = _build_session(config)
    try:
        if site == "himalayas":
            return scrape_himalayas(sess)
        if site == "jobicy":
            return scrape_jobicy(sess)
        if site == "remotive":
            return scrape_remotive(sess)
        if site == "arbeitnow":
            return scrape_arbeitnow(sess)
        if site == "wwr":
            return scrape_wwr(sess)
        if site == "hn":
            return scrape_hn_who_is_hiring(sess)
        if site == "remoteok":
            return scrape_remoteok(sess)
        if site == "ats":
            return scrape_ats_boards(sess, db_path=db_path)
        if site == "wellfound_global":
            return scrape_wellfound_global(sess, config)
        return [], {site: f"Unknown intl site: {site}"}
    finally:
        sess.close()
