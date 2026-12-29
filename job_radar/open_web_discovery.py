"""Open-Web Hiring Posts & Fresh-Funding Signal Discovery Engine.

Zero-CAPTCHA discovery across three public sources:
  1. Hacker News Algolia API ("Ask HN: Who is hiring?") -> RawJob(site="hn_open_web")
  2. Reddit public JSON/RSS hiring feeds (polite UA + 403/429 fallback) -> RawJob(site="reddit_hiring")
  3. Startup funding RSS feeds (TechCrunch, EU-Startups) -> funding_signals dicts
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from job_radar.enrichment import (
    EMAIL_RE,
    FREE_EMAIL_DOMAINS,
    IGNORED_EMAIL_PREFIXES,
    OBFUSCATED_EMAIL_RE,
)
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM_URL = "https://hn.algolia.com/api/v1/items/{story_id}"

REDDIT_SUBREDDITS: tuple[str, ...] = ("forhire", "remotework", "webdev", "reactjs")
REDDIT_USER_AGENT = "job-radar-open-web/1.0 (+https://github.com/local/job-radar; polite-discovery)"

FUNDING_RSS_FEEDS: dict[str, str] = {
    "techcrunch": "https://techcrunch.com/category/startups/feed/",
    "eu_startups": "https://www.eu-startups.com/feed/",
}

STACK_KEYWORDS_RE = re.compile(
    r"\b("
    r"typescript|react(?:\.?js)?|next\.?js|node\.?js|nestjs|nest\.?js|"
    r"full[\s-]?stack|fullstack|ai\s+engineer|llm|genai|generative\s+ai|agentic|ai\b"
    r")\b",
    re.IGNORECASE,
)

REMOTE_RE = re.compile(
    r"\b(remote|worldwide|anywhere|distributed|wfh|work\s+from\s+home)\b",
    re.IGNORECASE,
)

REDDIT_HIRING_RE = re.compile(r"\[hiring\]", re.IGNORECASE)
REDDIT_FOR_HIRE_RE = re.compile(r"\[for[\s-]?hire\]", re.IGNORECASE)

FUNDING_KEYWORD_RE = re.compile(
    r"\b("
    r"funding|raises?|raised|series\s+[a-d]|pre[\s-]?seed|seed\s+round|seed\s+funding|"
    r"secures?|backed\s+by|led\s+by|venture|closes?\s+\$|\$\d+(?:\.\d+)?\s*[mb]|€\d+(?:\.\d+)?\s*[mb]"
    r")\b",
    re.IGNORECASE,
)

_FUNDING_COMPANY_RE = re.compile(
    r"^\s*([A-Z0-9][A-Za-z0-9&.,'’+\-\s]{1,55}?)\s+"
    r"(?:raises?|raised|secures?|secured|lands?|landed|closes?|closed|bags?|bagged|"
    r"nabs?|nabbed|scores?|scored|gets?|receives?|announces?|locks?\s+in|picks?\s+up|"
    r"has\s+raised|just\s+raised)\b",
)

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_BREAK_RE = re.compile(r"<(?:p|br|div|li|/p|/div|/li)\b[^>]*>", re.IGNORECASE)
_SALARY_RE = re.compile(
    r"(?:[$€£]\s?\d{2,3}(?:,\d{3})*(?:\s*[kK])?\s*(?:[-–—to]+\s*[$€£]?\s?\d{2,3}(?:,\d{3})*(?:\s*[kK])?)?"
    r"|\b\d{2,3}\s?[kK]\s*[-–—]\s*\d{2,3}\s?[kK]\b)",
)
_ROLE_HINT_RE = re.compile(
    r"\b(engineer|developer|architect|lead|founding|fullstack|full[\s-]?stack|frontend|front[\s-]?end|"
    r"backend|back[\s-]?end|swe|software|ai|ml|react|node|typescript|next\.?js|nestjs)\b",
    re.IGNORECASE,
)
_LOCATION_HINT_RE = re.compile(
    r"\b(remote|onsite|on-site|hybrid|worldwide|global|us|usa|uk|eu|europe|nyc|sf|"
    r"san francisco|london|berlin|amsterdam|toronto|canada|india|anywhere)\b",
    re.IGNORECASE,
)


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _clean_html(raw: str) -> str:
    """Convert HTML fragment to clean plain text preserving line breaks."""
    if not raw:
        return ""
    text = _HTML_BREAK_RE.sub("\n", raw)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _normalize_date(raw_date: str) -> str:
    """Normalize ISO-8601 or RFC-2822 dates to YYYY-MM-DD."""
    s = (raw_date or "").strip()
    if not s:
        return _utc_today()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        dt = parsedate_to_datetime(s)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return s[:10] if len(s) >= 10 else s


def extract_emails(text: str) -> list[str]:
    """Extract plain and obfuscated ([at]/[dot]) corporate hiring emails."""
    if not text:
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(addr: str) -> None:
        clean = addr.strip().lower().rstrip(".,;:)>]")
        if "@" not in clean or clean in seen:
            return
        local, domain = clean.rsplit("@", 1)
        local_head = re.split(r"[._+-]", local)[0]
        if local in IGNORED_EMAIL_PREFIXES or local_head in IGNORED_EMAIL_PREFIXES:
            return
        if domain in FREE_EMAIL_DOMAINS:
            return
        if any(domain.endswith(f".{bad}") for bad in FREE_EMAIL_DOMAINS):
            return
        seen.add(clean)
        found.append(clean)

    for m in EMAIL_RE.finditer(text):
        _add(m.group(1))

    for m in OBFUSCATED_EMAIL_RE.finditer(text):
        local = m.group(1).strip().lower()
        raw_dom = m.group(2)
        # Cut off at sentence-ending ". NextWord" while preserving explicit "[dot]" / "(dot)"
        raw_dom = re.split(r"\.\s+", raw_dom, maxsplit=1)[0]
        dom = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", raw_dom, flags=re.IGNORECASE)
        dom = re.sub(r"\s*\.\s*", ".", dom).strip().lower().rstrip(".")
        _add(f"{local}@{dom}")

    return found


def _extract_apply_url(text: str, *, exclude_hosts: tuple[str, ...] = ()) -> str:
    """Return the first external http(s) URL in text."""
    for m in _URL_RE.finditer(text or ""):
        url = m.group(0).rstrip(".,;:)>]")
        host = (urlparse(url).hostname or "").lower()
        if not host:
            continue
        if any(host == ex or host.endswith(f".{ex}") for ex in exclude_hosts):
            continue
        return url
    return ""


def _extract_salary(text: str) -> str:
    m = _SALARY_RE.search(text or "")
    return m.group(0).strip() if m else ""


def _extract_stack_skills(text: str) -> list[str]:
    skills: list[str] = []
    seen: set[str] = set()
    for m in STACK_KEYWORDS_RE.finditer(text or ""):
        tok = re.sub(r"\s+", " ", m.group(0).strip())
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            skills.append(tok)
    return skills


def _parse_hn_header(first_line: str) -> tuple[str, str, str]:
    """Parse HN pipe-delimited header line into (company, title, location)."""
    parts = [p.strip() for p in first_line.split("|") if p.strip()]
    if not parts:
        return "", "Full-Stack / AI Engineer", "Remote"

    company = re.sub(r"https?://\S+", "", parts[0]).strip(" ()-–—:")
    if len(company) > 80:
        company = company[:80].strip()

    title = ""
    location = ""
    for seg in parts[1:]:
        if not title and _ROLE_HINT_RE.search(seg) and not re.fullmatch(r"(?i)remote|onsite|hybrid", seg):
            title = seg[:120].strip()
        elif not location and _LOCATION_HINT_RE.search(seg):
            location = seg[:80].strip()

    if not title:
        title = parts[1][:120].strip() if len(parts) > 1 and not _LOCATION_HINT_RE.fullmatch(parts[1]) else "Full-Stack / AI Engineer"
    if not location:
        location = "Remote"
    return company, title, location


def parse_hn_comment(comment: dict[str, Any]) -> RawJob | None:
    """Convert a single HN 'Who is hiring?' comment item into a RawJob if it matches criteria."""
    if not isinstance(comment, dict):
        return None
    if comment.get("deleted") or comment.get("dead"):
        return None
    raw_text = comment.get("text") or ""
    if not raw_text:
        return None

    clean_text = _clean_html(raw_text)
    if not clean_text:
        return None

    if not STACK_KEYWORDS_RE.search(clean_text):
        return None
    if not REMOTE_RE.search(clean_text):
        return None

    comment_id = str(comment.get("id") or "").strip()
    if not comment_id:
        comment_id = hashlib.sha1(clean_text[:120].encode("utf-8", errors="ignore")).hexdigest()[:12]

    first_line = clean_text.splitlines()[0]
    company, title, location = _parse_hn_header(first_line)
    if not company:
        return None

    job_url = f"https://news.ycombinator.com/item?id={comment_id}"
    apply_url = _extract_apply_url(
        clean_text,
        exclude_hosts=("news.ycombinator.com", "ycombinator.com"),
    )
    company_url = ""
    if apply_url:
        parsed = urlparse(apply_url)
        if parsed.scheme and parsed.netloc:
            company_url = f"{parsed.scheme}://{parsed.netloc}"

    emails = extract_emails(clean_text)
    date_posted = _normalize_date(str(comment.get("created_at") or ""))
    skills = _extract_stack_skills(clean_text)
    salary_text = _extract_salary(clean_text)
    dedupe_key = build_dedupe_key(title, company, location, is_remote=True)

    return RawJob(
        site="hn_open_web",
        board_job_id=f"hn_open_web:{comment_id}",
        title=title,
        company=company,
        location=location,
        is_remote=True,
        date_posted=date_posted,
        job_url=job_url,
        job_url_direct=apply_url or job_url,
        company_url=company_url,
        company_url_direct=company_url,
        description=clean_text,
        salary_text=salary_text,
        skills=skills,
        emails_from_board=emails,
        search_pool="open_web_hn",
        dedupe_key=dedupe_key,
        market="intl_remote",
        source_priority=2,
    )


def fetch_hn_hiring_jobs(
    session: requests.Session,
    *,
    max_comments: int = 150,
    timeout: float = 8.0,
) -> tuple[list[RawJob], dict[str, Any]]:
    """Fetch latest 'Ask HN: Who is hiring?' story and parse matching remote stack jobs."""
    meta: dict[str, Any] = {
        "hn_story_id": "",
        "hn_comments_scanned": 0,
        "hn_jobs": 0,
        "errors": [],
    }

    try:
        resp = session.get(
            HN_SEARCH_URL,
            params={
                "query": "Ask HN: Who is hiring?",
                "tags": "story",
                "hitsPerPage": 10,
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        hits = (resp.json() or {}).get("hits") or []
    except Exception as exc:
        meta["errors"].append(f"hn_search: {exc}")
        return [], meta

    story_id = ""
    for hit in hits:
        title = str(hit.get("title") or "")
        if "who is hiring" in title.lower():
            story_id = str(hit.get("objectID") or hit.get("id") or "")
            if story_id:
                break

    if not story_id:
        meta["errors"].append("hn_search: no 'Who is hiring?' story found")
        return [], meta

    meta["hn_story_id"] = story_id
    try:
        item_resp = session.get(HN_ITEM_URL.format(story_id=story_id), timeout=timeout)
        item_resp.raise_for_status()
        story = item_resp.json() or {}
    except Exception as exc:
        meta["errors"].append(f"hn_item({story_id}): {exc}")
        return [], meta

    children = (story.get("children") or [])[: max(0, int(max_comments))]
    meta["hn_comments_scanned"] = len(children)

    jobs: list[RawJob] = []
    for child in children:
        job = parse_hn_comment(child)
        if job is not None:
            jobs.append(job)

    meta["hn_jobs"] = len(jobs)
    return jobs, meta


def _parse_reddit_company_and_title(raw_title: str) -> tuple[str, str]:
    """Extract (company, clean_title) from a Reddit [Hiring] post title."""
    cleaned = re.sub(r"^\s*(?:\[[^\]]+\]\s*)+", "", raw_title or "").strip()
    if not cleaned:
        return "Reddit Employer", "Remote Engineer"

    m_at = re.search(r"^(.+?)\s+(?:at|@)\s+([A-Z][A-Za-z0-9&.,'+\- ]{1,50}?)(?:\s*[-–—|(]|$)", cleaned)
    if m_at:
        return m_at.group(2).strip(), m_at.group(1).strip()

    for sep in (" - ", " – ", " — ", " | ", ": "):
        if sep in cleaned:
            left, right = cleaned.split(sep, 1)
            left = left.strip()
            right = right.strip()
            if left and right:
                if _ROLE_HINT_RE.search(left) and not _ROLE_HINT_RE.search(right):
                    return right[:80], left[:120]
                return left[:80], right[:120]

    return "Reddit Employer", cleaned[:120]


def parse_reddit_post(
    *,
    post_id: str,
    title: str,
    body: str,
    permalink: str,
    created_utc: float | str | None,
    subreddit: str,
    author: str = "",
) -> RawJob | None:
    """Convert a Reddit post (from JSON or RSS) to a RawJob if it is a matching [Hiring] post."""
    full_title = (title or "").strip()
    if not full_title:
        return None
    if REDDIT_FOR_HIRE_RE.search(full_title):
        return None
    if not REDDIT_HIRING_RE.search(full_title):
        return None

    clean_body = _clean_html(body or "")
    combined = f"{full_title}\n{clean_body}"
    if not STACK_KEYWORDS_RE.search(combined):
        return None

    company, clean_title = _parse_reddit_company_and_title(full_title)
    if company == "Reddit Employer" and author:
        company = f"u/{author}"

    is_remote = bool(REMOTE_RE.search(combined)) or subreddit.lower() == "remotework"
    location = "Remote" if is_remote else ""

    if permalink.startswith("http"):
        job_url = permalink
    elif permalink:
        job_url = f"https://www.reddit.com{permalink}"
    else:
        job_url = f"https://www.reddit.com/r/{subreddit}/"

    apply_url = _extract_apply_url(
        clean_body,
        exclude_hosts=("reddit.com", "redd.it", "i.redd.it"),
    )
    emails = extract_emails(combined)

    if isinstance(created_utc, (int, float)) and created_utc > 0:
        date_posted = datetime.fromtimestamp(created_utc, tz=timezone.utc).strftime("%Y-%m-%d")
    else:
        date_posted = _normalize_date(str(created_utc or ""))

    pid = (post_id or "").strip() or hashlib.sha1(job_url.encode("utf-8")).hexdigest()[:12]
    skills = _extract_stack_skills(combined)
    salary_text = _extract_salary(combined)
    dedupe_key = build_dedupe_key(clean_title, company, location, is_remote=is_remote)

    return RawJob(
        site="reddit_hiring",
        board_job_id=f"reddit_hiring:{pid}",
        title=clean_title,
        company=company,
        location=location or "Remote",
        is_remote=is_remote,
        date_posted=date_posted,
        job_url=job_url,
        job_url_direct=apply_url or job_url,
        company_url="",
        company_url_direct="",
        description=clean_body or full_title,
        salary_text=salary_text,
        skills=skills,
        emails_from_board=emails,
        search_pool=f"open_web_reddit_{subreddit}",
        dedupe_key=dedupe_key,
        market="intl_remote",
        source_priority=3,
    )


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if tag else ""


def _parse_reddit_rss(xml_text: str, subreddit: str) -> list[RawJob]:
    """Parse Reddit Atom/RSS XML into matching hiring RawJobs."""
    jobs: list[RawJob] = []
    if not xml_text:
        return jobs
    root = ET.fromstring(xml_text)
    for elem in root.iter():
        if _local_tag(elem.tag) not in ("entry", "item"):
            continue
        title = ""
        body = ""
        link = ""
        pub = ""
        post_id = ""
        author = ""
        for child in elem:
            ctag = _local_tag(child.tag)
            if ctag == "title":
                title = (child.text or "").strip()
            elif ctag in ("content", "description", "summary"):
                body = child.text or ""
            elif ctag == "link":
                link = (child.attrib.get("href") or child.text or "").strip()
            elif ctag in ("updated", "published", "pubdate"):
                pub = (child.text or "").strip()
            elif ctag in ("id", "guid"):
                post_id = (child.text or "").strip()
            elif ctag == "author":
                for ac in child:
                    if _local_tag(ac.tag) == "name" and ac.text:
                        author = ac.text.strip().lstrip("/u/")
        job = parse_reddit_post(
            post_id=post_id,
            title=title,
            body=body,
            permalink=link,
            created_utc=pub,
            subreddit=subreddit,
            author=author,
        )
        if job is not None:
            jobs.append(job)
    return jobs


def fetch_reddit_hiring_jobs(
    session: requests.Session,
    *,
    subreddits: tuple[str, ...] = REDDIT_SUBREDDITS,
    timeout: float = 8.0,
) -> tuple[list[RawJob], dict[str, Any]]:
    """Fetch [Hiring] posts from Reddit JSON feeds with polite UA and RSS fallback on 403/429."""
    headers = {"User-Agent": REDDIT_USER_AGENT, "Accept": "application/json"}
    jobs: list[RawJob] = []
    meta: dict[str, Any] = {
        "reddit_jobs": 0,
        "reddit_fallbacks": 0,
        "errors": [],
    }

    for sub in subreddits:
        json_url = f"https://www.reddit.com/r/{sub}/new.json?limit=50"
        use_rss_fallback = False
        try:
            resp = session.get(json_url, headers=headers, timeout=timeout)
            if resp.status_code in (403, 429):
                use_rss_fallback = True
            else:
                resp.raise_for_status()
                children = ((resp.json() or {}).get("data") or {}).get("children") or []
                for item in children:
                    data = item.get("data") if isinstance(item, dict) else None
                    if not isinstance(data, dict):
                        continue
                    job = parse_reddit_post(
                        post_id=str(data.get("id") or ""),
                        title=str(data.get("title") or ""),
                        body=str(data.get("selftext") or ""),
                        permalink=str(data.get("permalink") or data.get("url") or ""),
                        created_utc=data.get("created_utc"),
                        subreddit=sub,
                        author=str(data.get("author") or ""),
                    )
                    if job is not None:
                        jobs.append(job)
        except Exception as exc:
            meta["errors"].append(f"reddit_json({sub}): {exc}")
            use_rss_fallback = True

        if use_rss_fallback:
            meta["reddit_fallbacks"] += 1
            rss_url = f"https://www.reddit.com/r/{sub}/new/.rss"
            try:
                rss_resp = session.get(
                    rss_url,
                    headers={"User-Agent": REDDIT_USER_AGENT, "Accept": "application/atom+xml, application/rss+xml, text/xml"},
                    timeout=timeout,
                )
                if rss_resp.status_code in (403, 429):
                    meta["errors"].append(f"reddit_rss({sub}): HTTP {rss_resp.status_code}")
                    continue
                rss_resp.raise_for_status()
                jobs.extend(_parse_reddit_rss(rss_resp.text, sub))
            except Exception as exc:
                meta["errors"].append(f"reddit_rss({sub}): {exc}")

    meta["reddit_jobs"] = len(jobs)
    return jobs, meta


def _extract_funded_company(headline: str) -> str:
    """Extract startup/agency company name from a funding headline."""
    clean = re.sub(r"\s+", " ", (headline or "").strip())
    m = _FUNDING_COMPANY_RE.match(clean)
    if m:
        return m.group(1).strip(" ,:;–—-")
    for sep in (" — ", " – ", ": ", " - "):
        if sep in clean:
            head = clean.split(sep, 1)[0].strip()
            if 1 <= len(head.split()) <= 5:
                return head
    return clean.split(" ", 2)[0].strip(" ,:;–—-") if clean else "Unknown"


def parse_funding_rss(xml_text: str, source: str) -> tuple[list[dict[str, str]], int]:
    """Parse an RSS/Atom feed and return (funding_signals, items_scanned)."""
    if not xml_text:
        return [], 0
    root = ET.fromstring(xml_text)
    signals: list[dict[str, str]] = []
    scanned = 0

    for elem in root.iter():
        if _local_tag(elem.tag) not in ("item", "entry"):
            continue
        scanned += 1
        headline = ""
        summary = ""
        url = ""
        published_at = ""
        for child in elem:
            ctag = _local_tag(child.tag)
            if ctag == "title":
                headline = _clean_html(child.text or "")
            elif ctag in ("description", "summary", "content"):
                summary = _clean_html(child.text or "")
            elif ctag == "link":
                url = (child.attrib.get("href") or child.text or "").strip()
            elif ctag in ("pubdate", "published", "updated"):
                published_at = _normalize_date(child.text or "")

        if not headline:
            continue
        if not FUNDING_KEYWORD_RE.search(f"{headline}\n{summary}"):
            continue

        company = _extract_funded_company(headline)
        signals.append(
            {
                "company": company,
                "headline": headline,
                "url": url,
                "published_at": published_at or _utc_today(),
                "source": source,
            }
        )

    return signals, scanned


def fetch_funding_signals(
    session: requests.Session,
    *,
    feeds: dict[str, str] | None = None,
    timeout: float = 8.0,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Poll public tech funding RSS feeds and extract newly funded startup signals."""
    active_feeds = feeds if feeds is not None else FUNDING_RSS_FEEDS
    signals: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    meta: dict[str, Any] = {
        "funding_items_scanned": 0,
        "funding_signals": 0,
        "errors": [],
    }

    headers = {"User-Agent": REDDIT_USER_AGENT, "Accept": "application/rss+xml, application/xml, text/xml"}
    for source, url in active_feeds.items():
        try:
            resp = session.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            feed_signals, scanned = parse_funding_rss(resp.text, source)
            meta["funding_items_scanned"] += scanned
            for sig in feed_signals:
                key = (sig["company"].lower(), sig["url"])
                if key not in seen:
                    seen.add(key)
                    signals.append(sig)
        except Exception as exc:
            meta["errors"].append(f"funding_rss({source}): {exc}")

    meta["funding_signals"] = len(signals)
    return signals, meta


def save_funding_signals(signals: list[dict[str, str]], output_path: Path) -> Path:
    """Persist structured funding signals to JSON (e.g. output/funding_signals.json)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(signals, indent=2, ensure_ascii=False), encoding="utf-8")
    return output_path


def run_open_web_discovery(
    max_hn_comments: int = 150,
    timeout: float = 8.0,
    *,
    session: requests.Session | None = None,
) -> tuple[list[RawJob], list[dict[str, str]], dict[str, Any]]:
    """Run all three zero-CAPTCHA open-web discovery sources.

    Returns:
        (raw_jobs, funding_signals, stats_dict)
    """
    owns_session = session is None
    http = session if session is not None else requests.Session()
    try:
        hn_jobs, hn_meta = fetch_hn_hiring_jobs(http, max_comments=max_hn_comments, timeout=timeout)
        reddit_jobs, reddit_meta = fetch_reddit_hiring_jobs(http, timeout=timeout)
        funding_signals, funding_meta = fetch_funding_signals(http, timeout=timeout)
    finally:
        if owns_session:
            http.close()

    deduped_jobs: list[RawJob] = []
    seen_keys: set[str] = set()
    for job in [*hn_jobs, *reddit_jobs]:
        key = job.dedupe_key or build_dedupe_key(job.title, job.company, job.location, job.is_remote)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        deduped_jobs.append(job)

    errors = [*hn_meta["errors"], *reddit_meta["errors"], *funding_meta["errors"]]
    stats: dict[str, Any] = {
        "hn_story_id": hn_meta["hn_story_id"],
        "hn_comments_scanned": hn_meta["hn_comments_scanned"],
        "hn_jobs": hn_meta["hn_jobs"],
        "reddit_jobs": reddit_meta["reddit_jobs"],
        "reddit_fallbacks": reddit_meta["reddit_fallbacks"],
        "funding_items_scanned": funding_meta["funding_items_scanned"],
        "funding_signals": funding_meta["funding_signals"],
        "total_jobs": len(deduped_jobs),
        "errors": errors,
    }
    return deduped_jobs, funding_signals, stats
