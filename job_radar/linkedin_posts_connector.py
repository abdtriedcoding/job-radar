"""Read-only Playwright connector for LinkedIn hiring posts (Home Feed + Content Search).

Uses the user's own logged-in local Chromium profile (stored in gitignored
``data/linkedin_posts_profile``) to scan:

1. Personal Home Feed (sorted by Recent) — captures recruiter/founder/member
   hiring posts already surfacing in your network.
2. Targeted Content Searches (filtered to Posts + Past Week / 24h / Month,
   sorted by Latest) — captures hiring posts beyond your immediate network.

Design principles:
* **Strictly read-only** — never likes, comments, reposts, follows, or DMs.
* **Zero artificial post cap** — keeps scrolling until posts are consistently
  older than ``hours_old`` (default 168h / 7 days) or the feed/results end.
* **Hard circuit breaker** — aborts immediately on any login wall, CAPTCHA,
  or security verification checkpoint with zero retries.
* **Standard output** — emits normalized ``RawJob`` rows with
  ``site="linkedin_posts"`` so filtering, deduplication, MX verification,
  SQLite tracking, dashboard export, and Gmail draft staging work seamlessly.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from job_radar.config import (
    LINKEDIN_POSTS_IDLE_SCROLLS,
    LINKEDIN_POSTS_PROFILE_DIR,
    LINKEDIN_POSTS_QUERIES,
    LINKEDIN_POSTS_SCROLL_JITTER_SEC,
    LINKEDIN_POSTS_STALE_STREAK,
    RunConfig,
)
from job_radar.enrichment import EMAIL_RE, IGNORED_DOMAINS, IGNORED_EMAIL_PREFIXES
from job_radar.image_ocr import extract_text_from_image_urls, filter_post_image_urls, normalize_ocr_email_text

_OBFUSCATED_EMAIL_LOCAL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]{1,64})\s*(?:\[at\]|\(at\)|\{at\})\s*"
    r"([A-Za-z0-9-]+(?:\s*(?:\[dot\]|\(dot\)|\{dot\})\s*[A-Za-z0-9-]+|\.[A-Za-z0-9-]+)+)",
    re.IGNORECASE,
)
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key

log = logging.getLogger(__name__)

_BASE_URL = "https://www.linkedin.com"
_FEED_RECENT_URL = f"{_BASE_URL}/feed/?sortBy=%22date_posted%22"
_CONTENT_SEARCH_URL = (
    f"{_BASE_URL}/search/results/content/"
    "?keywords={keywords}&origin=FACETED_SEARCH&datePosted=%22{date_posted}%22&sortBy=%22date_posted%22"
)

_ACTIVITY_ID_RE = re.compile(r"(?:urn:li:(?:activity|ugcPost|share):|activity-|ugcPost-)(\d{10,22})")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)

_CHECKPOINT_MARKERS = (
    "/login",
    "/uas/login",
    "/checkpoint/",
    "/authwall",
    "security verification",
    "verify you are human",
    "quick verification",
)

# Relative age tokens shown in LinkedIn post headers: "2h", "3d", "1w", "45m", "2mo", "1y", "now"
_REL_AGE_RE = re.compile(
    r"(?:^|[\s•·|])(?:just\s+now|(now)|(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|wk|wks|week|weeks|mo|mos|month|months|y|yr|yrs|year|years))(?=$|[\s•·|,])",
    re.IGNORECASE,
)

# Explicit hiring-intent patterns (must match at least one).
_HIRING_INTENT_RE = re.compile(
    r"\b("
    r"we(?:'|’)?re\s+hiring|we\s+are\s+hiring|i(?:'|’)?m\s+hiring|i\s+am\s+hiring|"
    r"is\s+hiring|are\s+hiring|team\s+is\s+hiring|company\s+is\s+hiring|"
    r"now\s+hiring|actively\s+hiring|urgently\s+hiring|hiring\s+now|hiring\s+alert|"
    r"hiring\s+(?:a|an|for|multiple|\d+)\b|hiring\s*:|"
    r"open\s+(?:role|roles|position|positions|opportunity|opportunities)|"
    r"join\s+our\s+(?:team|engineering|startup)|"
    r"looking\s+for\s+(?:a|an|experienced|talented|skilled|passionate|\d+)?\s*"
    r"(?:full[\s-]*stack|front[\s-]*end|back[\s-]*end|software|react|next\.?js|node\.?js|nestjs|typescript|mern|ai|product|founding|web)\s*"
    r"(?:developer|engineer|dev|sde|lead)?|"
    r"(?:send|share|drop|email|mail|forward|dm)\s+(?:me\s+)?(?:your|ur)\s+(?:resume|cv|portfolio|profile)|"
    r"apply\s+(?:here|now|at|via|below)|"
    r"#hiring|#wearehiring|#nowhiring|#hiringalert|#techhiring"
    r")\b",
    re.IGNORECASE,
)

# Strong company-side hiring override (prevents false rejections when a recruiter posts "no longer open to..." etc.).
_STRONG_EMPLOYER_HIRING_RE = re.compile(
    r"\b(we(?:'|’)?re\s+hiring|we\s+are\s+hiring|our\s+team\s+is\s+hiring|is\s+hiring\s+(?:a|an|for)|"
    r"(?:send|share|drop|email|mail)\s+(?:your|ur)\s+(?:resume|cv)\s+(?:to|at)|apply\s+(?:here|now|at)\s*:?)\b",
    re.IGNORECASE,
)

# Job-seeker / non-hiring noise patterns.
_NOISE_POST_RE = re.compile(
    r"\b("
    r"#opentowork|open\s+to\s+work|open\s+to\s+opportunities|open\s+for\s+opportunities|"
    r"i(?:'|’)?m\s+(?:actively\s+)?looking\s+for\s+(?:a|an|my\s+next|new)|"
    r"i\s+am\s+(?:actively\s+)?looking\s+for\s+(?:a|an|my\s+next|new)|"
    r"seeking\s+(?:a\s+)?new\s+(?:role|opportunity|position)|"
    r"excited\s+to\s+(?:announce|share)\s+that\s+i(?:'|’)?(?:ve|am)\s+(?:joined|starting|graduated)|"
    r"happy\s+to\s+share\s+that\s+i(?:'|’)?(?:ve|am)\s+(?:joined|starting|completed)|"
    r"thrilled\s+to\s+(?:announce|share)\s+that\s+i(?:'|’)?(?:ve|am)\s+(?:joined|starting)|"
    r"looking\s+for\s+a\s+job|help\s+me\s+find\s+a\s+job|please\s+refer\s+me|any\s+referrals?"
    r")\b",
    re.IGNORECASE,
)

_ROLE_EXTRACTION_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate|mid[- ]?level|founding|staff)?\s*full[\s-]*stack\s+(?:ai\s+)?(?:software\s+)?(?:developer|engineer|dev))\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*(?:front[\s-]*end|ui)\s+(?:developer|engineer|dev))\b", re.I), "Frontend", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*(?:back[\s-]*end)\s+(?:developer|engineer|dev))\b", re.I), "Backend", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*(?:react(?:\.?js)?|next\.?js)\s+(?:developer|engineer|dev))\b", re.I), "Frontend", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*(?:node(?:\.?js)?|nestjs)\s+(?:developer|engineer|dev))\b", re.I), "Backend", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*mern\s*(?:stack\s+)?(?:developer|engineer|dev))\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|founding)?\s*(?:applied\s+)?(?:ai|genai|gen\s*ai|llm)\s+(?:software\s+)?engineer)\b", re.I), "AI (FullStack)", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|founding)?\s*product\s+engineer)\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|founding)?\s*founding\s+engineer)\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*typescript\s+(?:developer|engineer|dev))\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior|associate)?\s*software\s+(?:development\s+)?(?:engineer|developer)(?:\s*(?:i{1,3}|[1-3]))?)\b", re.I), "FullStack", ""),
    (re.compile(r"\b(sde[\s-]*(?:i|ii|1|2))\b", re.I), "FullStack", ""),
    (re.compile(r"\b((?:senior|sr\.?|lead|junior)?\s*web\s+(?:developer|engineer))\b", re.I), "FullStack", ""),
)

_FREE_EMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me", "protonmail.com",
    "rediffmail.com", "aol.com", "zoho.com", "mail.com",
}

_ATS_HOST_HINTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
    "bamboohr.com", "myworkdayjobs.com", "pinpointhq.com", "teamtailor.com", "recruitee.com",
    "personio.com", "wellfound.com", "ycombinator.com", "workatastartup.com", "dover.com",
    "rippling.com", "freshteam.com", "keka.com", "darwinbox.in", "zohorecruit", "tally.so",
    "forms.gle", "docs.google.com/forms", "typeform.com", "airtable.com", "notion.so", "notion.site",
)

_LOCATION_EXTRACT_RE = re.compile(
    r"(?:^|\n|\|)\s*(?:location|loc|work\s*mode|where)\s*[:\-–]\s*([^\n|]{2,70})",
    re.IGNORECASE,
)

_EXP_LINE_RE = re.compile(
    r"(?:^|\n|\|)\s*(?:experience|exp|yoe)\s*[:\-–]\s*([^\n|]{1,40})",
    re.IGNORECASE,
)

_EXP_INLINE_RE = re.compile(r"\b(\d+\s*(?:\+|[-–to]{1,3}\s*\d+)\s*(?:years?|yrs?)(?:\s+of\s+experience)?)\b", re.I)

_SALARY_LINE_RE = re.compile(
    r"(?:^|\n|\|)\s*(?:salary|ctc|compensation|comp|pay|package)\s*[:\-–]\s*([^\n|]{2,60})",
    re.IGNORECASE,
)

_REMOTE_RE = re.compile(
    r"\b(remote|work\s+from\s+home|wfh|fully\s+remote|100%\s+remote|anywhere|distributed\s+team)\b",
    re.IGNORECASE,
)

_FOREIGN_HINT_RE = re.compile(
    r"\b(worldwide|global\s+remote|anywhere|usd|\$\s?\d{2,3}k|gbp|£\s?\d{2,3}k|eur|€\s?\d{2,3}k|"
    r"united\s+states|usa|uk|london|europe|berlin|amsterdam|dubai|uae|singapore|canada|australia|san\s+francisco|new\s+york)\b",
    re.IGNORECASE,
)

_COMPANY_AT_RE = re.compile(r"\b(?:at|@)\s+([A-Z][A-Za-z0-9&.'\- ]{1,40}?)(?=\s*(?:[|•·,()\n]|$))")
_COMPANY_IS_HIRING_RE = re.compile(
    r"(?:^|\n)\s*(?:🚀|🔥|📢|💼|✨|\s)*([A-Z][A-Za-z0-9&.'\- ]{1,40}?)\s+is\s+(?:actively\s+|urgently\s+)?hiring\b"
)
_COMPANY_JOIN_RE = re.compile(
    r"\bjoin\s+(?:us\s+at\s+|the\s+team\s+at\s+)?([A-Z][A-Za-z0-9&.'\- ]{1,36}?)(?=\s*(?:as|for|to|!|\.|,|\n|$))"
)

_BAD_COMPANY_TOKENS = {
    "stealth", "stealth startup", "freelance", "self-employed", "self employed",
    "open to work", "our team", "us", "the team", "a fast", "a growing", "my team",
    "linkedin", "hiring", "remote", "anywhere", "your organisation", "your organization",
}

_BAD_COMPANY_PREFIXES = (
    "http", "www", "remote", "hiring", "if ", "when ", "while ", "our ", "your ",
    "this ", "that ", "these ", "we ", "you ", "who ", "any ", "some ", "many ",
    "please ", "click ", "apply ", "interested ", "check ", "dm ", "follow ",
)


class LinkedInPostsBlockedError(RuntimeError):
    """Raised when LinkedIn redirects to login, authwall, or a security checkpoint."""


# ---------------------------------------------------------------------------
# Pure parsing & classification helpers (unit-tested offline)
# ---------------------------------------------------------------------------

def map_hours_to_date_posted_filter(hours_old: int) -> str:
    """Map pipeline hours_old to LinkedIn content search datePosted facet."""
    if hours_old <= 24:
        return "past-24h"
    if hours_old <= 168:
        return "past-week"
    return "past-month"


def extract_activity_id(url_or_urn: str) -> str:
    """Extract numeric LinkedIn activity/ugcPost ID or SDUI card key from a URL/URN/componentkey."""
    s = (url_or_urn or "").strip()
    if not s:
        return ""
    m = _ACTIVITY_ID_RE.search(s)
    if m:
        return m.group(1)
    # New LinkedIn SDUI: componentkey="update-card-focus<KEY>FeedType_..."
    m2 = re.search(r"update-card-focus([A-Za-z0-9_-]{12,80})FeedType_", s)
    if m2:
        return m2.group(1)
    return ""


def parse_relative_post_age_days(age_text: str) -> float | None:
    """Parse LinkedIn post relative timestamp ('2h', '3d', '1w', '2mo') into age in days."""
    s = (age_text or "").strip().lower()
    if not s:
        return None
    m = _REL_AGE_RE.search(s)
    if not m:
        return None
    if m.group(1) or "just now" in s:
        return 0.0
    qty = float(m.group(2))
    unit = m.group(3).lower()
    if unit.startswith("s"):
        return qty / 86_400.0
    if unit.startswith("mi") or unit == "m":
        return qty / 1_440.0
    if unit.startswith("h"):
        return qty / 24.0
    if unit.startswith("d"):
        return qty
    if unit.startswith("w"):
        return qty * 7.0
    if unit.startswith("mo"):
        return qty * 30.0
    if unit.startswith("y"):
        return qty * 365.0
    return None


def age_days_to_iso_date(age_days: float | None, now: datetime | None = None) -> str:
    """Convert relative age in days to an ISO YYYY-MM-DD date string."""
    if age_days is None:
        return ""
    base = now or datetime.now(timezone.utc)
    return (base - timedelta(days=max(0.0, age_days))).strftime("%Y-%m-%d")


def is_hiring_post(text: str) -> tuple[bool, str]:
    """Deterministic zero-token gate deciding if a LinkedIn post is a hiring post."""
    body = (text or "").strip()
    if len(body) < 30:
        return False, "too_short"
    if _NOISE_POST_RE.search(body) and not _STRONG_EMPLOYER_HIRING_RE.search(body):
        return False, "jobseeker_or_noise"
    m = _HIRING_INTENT_RE.search(body)
    if not m:
        return False, "no_hiring_intent"
    return True, f"matched:{m.group(0).strip().lower()[:40]}"


def extract_emails_from_text(text: str) -> list[str]:
    """Extract clean, deduplicated recruiter/HR emails from post prose."""
    raw_found: list[str] = []
    for m in EMAIL_RE.findall(text or ""):
        raw_found.append(m.strip(".,;:()[]{}<>").lower())
    for user, host in _OBFUSCATED_EMAIL_LOCAL_RE.findall(text or ""):
        norm_host = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", host, flags=re.I)
        norm_host = re.sub(r"\s+", "", norm_host).strip(".").lower()
        raw_found.append(f"{user.lower()}@{norm_host}")

    cleaned: list[str] = []
    seen: set[str] = set()
    for email in raw_found:
        if "@" not in email or email in seen:
            continue
        local, dom = email.split("@", 1)
        if local in IGNORED_EMAIL_PREFIXES or dom in IGNORED_DOMAINS:
            continue
        if any(email.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
            continue
        seen.add(email)
        cleaned.append(email)
    return cleaned


def extract_external_apply_url(urls: list[str], text: str = "") -> str:
    """Pick the best non-LinkedIn apply/ATS/form URL from card links and post text."""
    candidates: list[str] = []
    for raw in list(urls or []):
        u = (raw or "").strip()
        # Unwrap LinkedIn outbound redirect wrappers: /safety/go/?url=<encoded>
        if "/safety/go/" in u and "url=" in u:
            from urllib.parse import parse_qs
            qs = parse_qs(urlparse(u).query)
            if qs.get("url"):
                u = qs["url"][0]
        candidates.append(u)
    if text:
        candidates.extend(_URL_IN_TEXT_RE.findall(text))

    best_ats = ""
    best_other = ""
    for raw in candidates:
        u = unquote((raw or "").strip().rstrip(".,;:)"))
        if not u.startswith(("http://", "https://")):
            continue
        parsed = urlparse(u)
        host = parsed.netloc.lower().lstrip("www.")
        if not host or "linkedin.com" in host:
            continue
        if any(h in u.lower() for h in _ATS_HOST_HINTS):
            return u
        if host == "lnkd.in":
            if not best_other:
                best_other = u
            continue
        if any(x in host for x in ("youtube.com", "youtu.be", "instagram.com", "facebook.com", "x.com", "twitter.com")):
            continue
        if not best_ats:
            best_ats = u
    return best_ats or best_other


def extract_role_and_track(text: str, default_track: str = "FullStack") -> tuple[str, str]:
    """Extract a concise role title and track from freeform post text."""
    body = text or ""
    for pat, track, _ in _ROLE_EXTRACTION_PATTERNS:
        m = pat.search(body)
        if m:
            raw_title = re.sub(r"\s+", " ", m.group(1)).strip(" -–:|,.")
            # Preserve casing for well-known acronyms
            title = raw_title.title()
            for acr, repl in (
                ("Sde", "SDE"), ("Ai", "AI"), ("Llm", "LLM"), ("Genai", "GenAI"),
                ("Mern", "MERN"), ("Ui", "UI"), ("Api", "API"), ("Sr.", "Sr."),
                ("Next.Js", "Next.js"), ("Node.Js", "Node.js"), ("React.Js", "React.js"),
                ("Nestjs", "NestJS"), ("Typescript", "TypeScript"),
            ):
                title = re.sub(rf"\b{re.escape(acr)}\b", repl, title)
            return title[:90], track
    # Fallback when post says "we're hiring" without a clean pattern match
    return "Software Engineer (LinkedIn Post)", default_track


def _clean_company_candidate(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", (name or "")).strip(" -–:|,.'\"()•·")
    low = cleaned.lower()
    if len(cleaned) < 2 or len(cleaned) > 45:
        return ""
    if low in _BAD_COMPANY_TOKENS or low.startswith(_BAD_COMPANY_PREFIXES):
        return ""
    return cleaned


def extract_company_from_post(
    author_name: str,
    author_headline: str,
    text: str,
    emails: list[str],
) -> str:
    """Best-effort company extraction from headline, post prose, or email domain."""
    m = _COMPANY_IS_HIRING_RE.search(text or "")
    if m:
        c = _clean_company_candidate(m.group(1))
        if c:
            return c

    m = _COMPANY_AT_RE.search(author_headline or "")
    if m:
        c = _clean_company_candidate(m.group(1))
        if c:
            return c

    m = _COMPANY_JOIN_RE.search(text or "")
    if m:
        c = _clean_company_candidate(m.group(1))
        if c:
            return c

    for email in emails:
        if "@" in email:
            dom = email.split("@", 1)[1].lower()
            if dom not in _FREE_EMAIL_DOMAINS and dom not in IGNORED_DOMAINS:
                stem = dom.split(".")[0].replace("-", " ").replace("_", " ").strip()
                if len(stem) >= 2:
                    return stem.title()

    author = (author_name or "").strip()
    if author:
        return f"{author} (LinkedIn)"
    return "Unknown (LinkedIn Post)"


def extract_location_from_post(text: str) -> str:
    m = _LOCATION_EXTRACT_RE.search(text or "")
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" -–:|,.")[:70]
    if _REMOTE_RE.search(text or ""):
        return "Remote"
    return ""


def extract_exp_from_post(text: str) -> str:
    m = _EXP_LINE_RE.search(text or "")
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" -–:|,.")[:40]
    m2 = _EXP_INLINE_RE.search(text or "")
    if m2:
        return m2.group(1).strip()[:40]
    return ""


def extract_salary_from_post(text: str) -> str:
    m = _SALARY_LINE_RE.search(text or "")
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" -–:|,.")[:60]
    return ""


def detect_post_is_remote(text: str, location: str = "") -> bool:
    return bool(_REMOTE_RE.search(f"{location}\n{text}"))


def post_dict_to_raw_job(
    post: dict[str, Any],
    search_pool: str,
    default_track: str = "FullStack",
    *,
    max_age_days: float = 7.0,
    now: datetime | None = None,
    enable_ocr: bool = False,
) -> RawJob | None:
    """Convert a scraped LinkedIn post card dict into a normalized RawJob (or None if skipped)."""
    text = str(post.get("text") or "").strip()
    if not text:
        return None

    age_days = post.get("age_days")
    if age_days is None:
        age_days = parse_relative_post_age_days(str(post.get("age_text") or ""))
    if age_days is not None and age_days > max_age_days + 0.25:
        return None

    ok, _reason = is_hiring_post(text)
    if not ok:
        return None

    author_name = str(post.get("author_name") or "").strip()
    author_headline = str(post.get("author_headline") or "").strip()
    author_url = str(post.get("author_url") or "").strip()

    activity_id = extract_activity_id(str(post.get("urn") or "") + " " + str(post.get("url") or ""))
    post_url = str(post.get("url") or "").strip()
    if not post_url and activity_id and activity_id.isdigit():
        post_url = f"{_BASE_URL}/feed/update/urn:li:activity:{activity_id}/"
    elif not post_url and author_url:
        post_url = author_url
    elif not post_url:
        post_url = str(post.get("_source_url") or f"{_BASE_URL}/feed/").strip()
    board_id = f"linkedin_posts:{activity_id}" if activity_id else f"linkedin_posts:{post_url or hash(text[:120])}"

    emails = extract_emails_from_text(text)
    ocr_emails: list[str] = []
    if enable_ocr and not emails:
        post_images = filter_post_image_urls(list(post.get("images") or []), max_images=2)
        if post_images:
            ocr_text = extract_text_from_image_urls(post_images, max_images=2)
            if ocr_text:
                ocr_emails = extract_emails_from_text(normalize_ocr_email_text(ocr_text))
                if ocr_emails:
                    emails = ocr_emails
                    log.info("linkedin_posts OCR extracted email(s) from image on %s: %s", board_id, ocr_emails)
    direct_url = extract_external_apply_url(list(post.get("links") or []), text)
    title, role_track = extract_role_and_track(text, default_track=default_track)
    company = extract_company_from_post(author_name, author_headline, text, emails)
    location = extract_location_from_post(text)
    is_remote = detect_post_is_remote(text, location)
    exp_range = extract_exp_from_post(text)
    salary_text = extract_salary_from_post(text)
    date_posted = age_days_to_iso_date(age_days, now=now)

    market = "intl_remote" if (is_remote and _FOREIGN_HINT_RE.search(text)) else "india_backup"
    if not location:
        location = "Remote" if is_remote else "India"

    header_parts = []
    if author_name:
        header_parts.append(f"Author: {author_name}")
    if author_headline:
        header_parts.append(f"Headline: {author_headline}")
    if author_url:
        header_parts.append(f"Profile: {author_url}")
    if post_url:
        header_parts.append(f"Post: {post_url}")
    if ocr_emails:
        header_parts.append(f"OCR Image Email: {', '.join(ocr_emails)}")
    full_desc = ("\n".join(header_parts) + "\n\n" + text) if header_parts else text

    return RawJob(
        site="linkedin_posts",
        board_job_id=board_id,
        title=title,
        company=company,
        location=location,
        is_remote=is_remote,
        date_posted=date_posted,
        job_url=post_url,
        job_url_direct=direct_url,
        company_url=author_url,
        company_url_direct="",
        description=full_desc,
        salary_text=salary_text,
        salary_source="post" if salary_text else "",
        experience_range=exp_range,
        skills=[],
        emails_from_board=emails,
        search_pool=search_pool,
        role_track=role_track,
        dedupe_key=build_dedupe_key(title, company, location, is_remote),
        market=market,
        country="IN" if market == "india_backup" else "",
        currency="",
        source_priority=2 if emails else 1,
        max_age_override_days=max(1, int(round(max_age_days))),
    )


# ---------------------------------------------------------------------------
# Playwright browser automation (read-only, persistent local profile)
# ---------------------------------------------------------------------------

def _is_checkpoint_or_login(page: Any) -> bool:
    url = (page.url or "").lower()
    if any(m in url for m in _CHECKPOINT_MARKERS):
        return True
    try:
        title = (page.title() or "").lower()
        if any(m in title for m in ("security verification", "log in or sign up", "sign in | linkedin")):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


_EXPAND_MORE_JS = """
() => {
  const buttons = document.querySelectorAll(
    'button.feed-shared-inline-show-more-text__see-more-less-toggle, button[aria-label*="see more" i], [role="listitem"] button'
  );
  let clicked = 0;
  for (const btn of buttons) {
    const label = (btn.innerText || btn.textContent || '').trim().toLowerCase().replace(/\\s+/g, ' ');
    if (label === '… more' || label === '... more' || label === '…more' || label === '...more' || label === 'see more') {
      try { btn.click(); clicked++; } catch (e) {}
    }
  }
  return clicked;
}
"""

_EXTRACT_CARDS_JS = """
() => {
  const seen = new Set();
  const out = [];

  // Prefer legacy containers if present, else new LinkedIn SDUI listitem cards.
  let containers = Array.from(document.querySelectorAll(
    'div.feed-shared-update-v2, div[data-urn^="urn:li:activity:"], div[data-id^="urn:li:activity:"], div[data-urn^="urn:li:ugcPost:"]'
  ));
  const isSdui = containers.length === 0;
  if (isSdui) {
    containers = Array.from(document.querySelectorAll('[role="listitem"]')).filter(el => {
      const ck = el.getAttribute('componentkey') || '';
      const txt = (el.innerText || '').trim();
      return ck.includes('update-card') || txt.startsWith('Feed post');
    });
  }

  for (const el of containers) {
    const urn = el.getAttribute('data-urn') || el.getAttribute('data-id') || el.getAttribute('componentkey') || '';
    const fullInner = (el.innerText || '').trim();
    if (!fullInner || fullInner.length < 25) continue;
    const key = urn || fullInner.slice(0, 140);
    if (seen.has(key)) continue;
    seen.add(key);

    let authorName = '';
    let authorHeadline = '';
    let authorUrl = '';
    let ageText = '';
    let bodyText = '';
    let postUrl = '';
    const externalLinks = [];

    if (!isSdui) {
      const actorLink = el.querySelector('a.update-components-actor__meta-link, a.update-components-actor__container-link, span.update-components-actor__name a');
      const nameEl = el.querySelector('.update-components-actor__name span[aria-hidden="true"], .update-components-actor__name, .update-components-actor__title span[aria-hidden="true"]');
      const headlineEl = el.querySelector('.update-components-actor__description span[aria-hidden="true"], .update-components-actor__description');
      const subDescEl = el.querySelector('.update-components-actor__sub-description span[aria-hidden="true"], .update-components-actor__sub-description, time');
      const textEl = el.querySelector('.feed-shared-update-v2__description, .update-components-text, .feed-shared-inline-show-more-text');
      authorName = nameEl ? (nameEl.innerText || '').trim() : '';
      authorHeadline = headlineEl ? (headlineEl.innerText || '').trim() : '';
      ageText = subDescEl ? (subDescEl.innerText || '').trim() : '';
      bodyText = textEl ? (textEl.innerText || '').trim() : '';
      const authorUrlRaw = actorLink ? (actorLink.getAttribute('href') || '') : '';
      authorUrl = authorUrlRaw ? (authorUrlRaw.startsWith('http') ? authorUrlRaw : ('https://www.linkedin.com' + authorUrlRaw)).split('?')[0] : '';
    } else {
      // SDUI card parsing from structured lines + semantic links
      const lines = fullInner.split('\\n').map(s => s.trim()).filter(Boolean);
      let startIdx = 0;
      if (lines[0] && lines[0].toLowerCase() === 'feed post') startIdx = 1;
      // Skip "Followed by ..." / "X liked this" / "X reposted this" preamble
      while (startIdx < Math.min(lines.length, 4) && /^(followed by|liked by|reposted|celebrated|commented|insightful|.*\\b(?:likes this|reposted this|commented on this))/i.test(lines[startIdx])) {
        startIdx++;
      }
      // Find relative age line (e.g. "2m •", "1d • Edited", "3w •")
      let ageIdx = -1;
      for (let i = startIdx; i < Math.min(lines.length, startIdx + 7); i++) {
        if (/^(?:just\\s+now|now|\\d+\\s*(?:s|m|h|d|w|mo|yr|y))\\s*(?:•|·|\\||$)/i.test(lines[i])) {
          ageIdx = i;
          ageText = lines[i];
          break;
        }
      }
      if (ageIdx > startIdx) {
        authorName = lines[startIdx].replace(/\\s*[•·]\\s*(?:1st|2nd|3rd\\+|following).*$/i, '').trim();
        const headerRest = lines.slice(startIdx + 1, ageIdx).filter(l => !/^[•·]\\s*(?:1st|2nd|3rd\\+)$/i.test(l));
        authorHeadline = headerRest.join(' | ').trim();
        let bodyStart = ageIdx + 1;
        while (bodyStart < lines.length && /^(follow|connect|following|pending|promoted)$/i.test(lines[bodyStart])) {
          bodyStart++;
        }
        bodyText = lines.slice(bodyStart).join('\\n').trim();
      } else {
        bodyText = lines.slice(startIdx).join('\\n').trim();
      }
      // Strip trailing reaction/action footer lines if present
      bodyText = bodyText.replace(/\\n(?:Like|Comment|Repost|Send|Celebrate|Support|Insightful)(?:\\n(?:Like|Comment|Repost|Send|Celebrate|Support|Insightful))*\\s*$/i, '').trim();

      const actorA = el.querySelector('a[href*="/in/"], a[href*="/company/"]');
      if (actorA) {
        const raw = actorA.getAttribute('href') || '';
        authorUrl = (raw.startsWith('http') ? raw : ('https://www.linkedin.com' + raw)).split('?')[0];
      }
    }

    const linkEls = Array.from(el.querySelectorAll('a[href]'));
    for (const a of linkEls) {
      const href = a.getAttribute('href') || '';
      if (!postUrl && (href.includes('/feed/update/') || href.includes('/posts/'))) {
        postUrl = href.startsWith('http') ? href : ('https://www.linkedin.com' + href);
      } else if (href.includes('/safety/go/')) {
        externalLinks.push(href);
      } else if (href.startsWith('http') && !href.includes('linkedin.com/in/') && !href.includes('linkedin.com/company/') && !href.includes('linkedin.com/feed/') && !href.includes('linkedin.com/search/')) {
        externalLinks.push(href);
      }
    }

    if (!bodyText) continue;

    // Collect hiring-flyer content images (skip avatars, logos, reaction icons)
    const images = [];
    for (const img of el.querySelectorAll('img[src]')) {
      const src = img.getAttribute('src') || '';
      const low = src.toLowerCase();
      if (!src.startsWith('http')) continue;
      if (low.includes('profile-displayphoto') || low.includes('company-logo') || low.includes('group-logo') || low.includes('static.licdn.com') || low.includes('shrink_100') || low.includes('shrink_200') || low.includes('emoji') || low.endsWith('.svg')) continue;
      const w = img.naturalWidth || img.width || 0;
      if (w > 0 && w < 180) continue;
      images.push(src);
    }

    out.push({
      urn: urn,
      url: postUrl.split('?')[0],
      author_name: authorName,
      author_headline: authorHeadline,
      author_url: authorUrl,
      age_text: ageText,
      text: bodyText,
      links: Array.from(new Set(externalLinks)).slice(0, 12),
      images: Array.from(new Set(images)).slice(0, 3),
    });
  }
  return out;
}
"""

_CLICK_SHOW_MORE_RESULTS_JS = """
() => {
  const buttons = Array.from(document.querySelectorAll('button'));
  for (const btn of buttons) {
    const t = (btn.innerText || btn.textContent || '').trim().toLowerCase();
    if (t === 'show more results' || t === 'see more results') {
      try { btn.click(); return true; } catch (e) {}
    }
  }
  return false;
}
"""


def _scroll_and_collect(
    page: Any,
    *,
    label: str,
    max_age_days: float,
    idle_scrolls_limit: int = LINKEDIN_POSTS_IDLE_SCROLLS,
    stale_streak_limit: int = LINKEDIN_POSTS_STALE_STREAK,
    known_ids: set[str] | None = None,
    known_streak_limit: int = 6,
    jitter: tuple[float, float] = LINKEDIN_POSTS_SCROLL_JITTER_SEC,
) -> list[dict[str, Any]]:
    """Continuously scroll a LinkedIn feed/search page with NO arbitrary post cap.

    Stops only when:
    * A checkpoint / authwall / login wall appears (raises LinkedInPostsBlockedError).
    * ``known_streak_limit`` consecutive newly-seen posts already exist in SQLite (high-water mark cursor).
    * ``stale_streak_limit`` consecutive newly-seen dated posts exceed ``max_age_days``.
    * ``idle_scrolls_limit`` consecutive scroll cycles yield zero new post URNs.
    """
    collected: dict[str, dict[str, Any]] = {}
    idle_scrolls = 0
    stale_streak = 0
    known_streak = 0
    scroll_num = 0

    while True:
        if _is_checkpoint_or_login(page):
            raise LinkedInPostsBlockedError(f"LinkedIn authwall/checkpoint hit during {label}: {page.url}")

        # Expand truncated posts before reading DOM
        try:
            expanded = page.evaluate(_EXPAND_MORE_JS)
            if expanded:
                time.sleep(0.35)
        except Exception:  # noqa: BLE001
            pass

        try:
            cards: list[dict[str, Any]] = page.evaluate(_EXTRACT_CARDS_JS) or []
        except Exception as exc:  # noqa: BLE001
            log.warning("linkedin_posts DOM extract error on %s: %s", label, exc)
            cards = []

        new_in_cycle = 0
        for card in cards:
            aid = extract_activity_id(str(card.get("urn") or "") + " " + str(card.get("url") or ""))
            key = aid or str(card.get("url") or "") or card.get("text", "")[:120]
            if not key or key in collected:
                continue
            age_days = parse_relative_post_age_days(str(card.get("age_text") or ""))
            card["age_days"] = age_days
            collected[key] = card
            new_in_cycle += 1

            if age_days is not None:
                if age_days > max_age_days + 0.25:
                    stale_streak += 1
                else:
                    stale_streak = 0

            if known_ids and aid:
                if f"lipost:{aid}" in known_ids or aid in known_ids:
                    known_streak += 1
                else:
                    known_streak = 0

        if known_ids and known_streak >= known_streak_limit:
            log.info(
                "linkedin_posts [%s]: hit high-water mark (%d consecutive already-seen posts; collected %d)",
                label, known_streak, len(collected),
            )
            break

        if stale_streak >= stale_streak_limit:
            log.info(
                "linkedin_posts [%s]: reached %d consecutive posts older than %.1fd (collected %d unique posts)",
                label, stale_streak, max_age_days, len(collected),
            )
            break

        if new_in_cycle == 0:
            idle_scrolls += 1
            # Try clicking "Show more results" button if present
            try:
                if page.evaluate(_CLICK_SHOW_MORE_RESULTS_JS):
                    idle_scrolls = max(0, idle_scrolls - 1)
                    time.sleep(random.uniform(*jitter))
            except Exception:  # noqa: BLE001
                pass
            if idle_scrolls >= idle_scrolls_limit:
                log.info(
                    "linkedin_posts [%s]: end of feed/results after %d idle scrolls (%d unique posts)",
                    label, idle_scrolls, len(collected),
                )
                break
        else:
            idle_scrolls = 0

        scroll_num += 1
        if scroll_num % 10 == 0:
            log.info(
                "linkedin_posts [%s]: scroll=%d collected=%d stale_streak=%d",
                label, scroll_num, len(collected), stale_streak,
            )

        try:
            page.evaluate("""() => {
              const items = document.querySelectorAll('[role="listitem"]');
              if (items.length > 0) {
                items[items.length - 1].scrollIntoView({ behavior: 'auto', block: 'end' });
              }
              const scrollers = [
                document.scrollingElement,
                document.querySelector('main'),
                document.querySelector('[role="main"]'),
                document.querySelector('.scaffold-layout__main'),
              ];
              for (const el of scrollers) {
                if (el && el.scrollHeight > el.clientHeight) {
                  el.scrollTop = el.scrollHeight;
                }
              }
              // Also scroll any overflow-y: auto/scroll container holding listitems
              if (items.length > 0) {
                let p = items[0].parentElement;
                while (p && p !== document.body) {
                  const oy = getComputedStyle(p).overflowY;
                  if ((oy === 'auto' || oy === 'scroll') && p.scrollHeight > p.clientHeight + 50) {
                    p.scrollTop = p.scrollHeight;
                  }
                  p = p.parentElement;
                }
              }
              window.scrollBy(0, Math.floor(window.innerHeight * 0.95));
            }""")
        except Exception:  # noqa: BLE001
            break
        time.sleep(random.uniform(*jitter))

    return list(collected.values())


def interactive_login_linkedin_posts(profile_dir: Path | None = None) -> bool:
    """Open a visible Chromium window so the user can log into LinkedIn once."""
    from playwright.sync_api import sync_playwright

    target_dir = profile_dir or LINKEDIN_POSTS_PROFILE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    print(f"\nOpening LinkedIn login in persistent profile: {target_dir}")
    print("Log into your LinkedIn account in the browser window. This script waits until you reach the feed.")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(target_dir),
            headless=False,
            viewport={"width": 1280, "height": 860},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{_BASE_URL}/feed/", wait_until="domcontentloaded", timeout=60_000)
            # Wait up to 5 minutes for user to finish logging in (handles 2FA/CAPTCHAs manually)
            deadline = time.time() + 300
            logged_in = False
            while time.time() < deadline:
                cur_url = (page.url or "").lower()
                if "/feed" in cur_url and not _is_checkpoint_or_login(page):
                    # Confirm feed container exists
                    try:
                        if page.locator("div.feed-shared-update-v2, main").first.is_visible(timeout=2000):
                            logged_in = True
                            break
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(2.0)
            if logged_in:
                print("Login detected and saved to persistent profile.")
                time.sleep(1.5)
                return True
            print("Timed out waiting for LinkedIn feed login.")
            return False
        finally:
            ctx.close()


def scrape_linkedin_posts(
    config: RunConfig,
    *,
    profile_dir: Path | None = None,
    headless: bool = True,
    raw_dump_path: Path | None = None,
    known_ids: set[str] | None = None,
) -> tuple[list[RawJob], dict[str, Any]]:
    """Run read-only Home Feed (Recent) + Content Search (past week/24h/month) with NO post cap."""
    from playwright.sync_api import sync_playwright

    target_dir = profile_dir or LINKEDIN_POSTS_PROFILE_DIR
    if not target_dir.exists() or not any(target_dir.iterdir()):
        msg = (
            f"LinkedIn posts profile not initialized at {target_dir}. "
            "Run once: python -m job_radar --login-linkedin-posts"
        )
        log.warning(msg)
        return [], {"error": msg, "raw_posts": 0, "hiring_jobs": 0}

    max_age_days = max(1.0, config.hours_old / 24.0)
    date_posted_facet = map_hours_to_date_posted_filter(config.hours_old)

    queries = [
        q for q in LINKEDIN_POSTS_QUERIES
        if not config.query_codes or str(q["code"]).upper() in config.query_codes
    ]

    all_raw_posts: dict[str, dict[str, Any]] = {}
    stats: dict[str, Any] = {
        "feed_posts": 0,
        "search_posts": 0,
        "queries_run": 0,
        "date_posted_facet": date_posted_facet,
        "max_age_days": max_age_days,
        "blocked": False,
        "error": "",
    }
    raw_jobs: list[RawJob] = []
    seen_job_ids: set[str] = set()

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(target_dir),
            headless=headless,
            viewport={"width": 1280, "height": 900},
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            # 1. Personal Home Feed (sorted by Recent)
            try:
                log.info("linkedin_posts: scanning personal Home Feed (Recent, last %.1f days, no cap)", max_age_days)
                page.goto(_FEED_RECENT_URL, wait_until="domcontentloaded", timeout=60_000)
                time.sleep(random.uniform(3.0, 5.0))
                if _is_checkpoint_or_login(page):
                    raise LinkedInPostsBlockedError(
                        "Not logged in or checkpoint active. Re-run: python -m job_radar --login-linkedin-posts"
                    )
                feed_cards = _scroll_and_collect(
                    page,
                    label="HOME_FEED",
                    max_age_days=max_age_days,
                    known_ids=known_ids,
                )
                stats["feed_posts"] = len(feed_cards)
                for card in feed_cards:
                    aid = extract_activity_id(str(card.get("urn") or "") + " " + str(card.get("url") or ""))
                    key = aid or str(card.get("url") or "") or card.get("text", "")[:120]
                    card["_pool"] = "LI-FEED"
                    card["_track"] = "FullStack"
                    card["_source_url"] = _FEED_RECENT_URL
                    all_raw_posts.setdefault(key, card)
            except LinkedInPostsBlockedError as exc:
                log.warning("linkedin_posts circuit breaker tripped: %s", exc)
                stats["blocked"] = True
                stats["error"] = str(exc)
                return [], stats

            # 2. Targeted Content Searches (Posts + datePosted + Latest)
            for q in queries:
                q_code = str(q["code"])
                q_term = str(q["search_term"])
                q_track = str(q["role_track"])
                url = _CONTENT_SEARCH_URL.format(
                    keywords=quote(q_term, safe=""),
                    date_posted=date_posted_facet,
                )
                try:
                    time.sleep(random.uniform(2.5, 4.8))
                    log.info("linkedin_posts: searching [%s] (%s, no cap)", q_code, date_posted_facet)
                    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                    time.sleep(random.uniform(2.8, 4.5))
                    cards = _scroll_and_collect(
                        page,
                        label=f"SEARCH-{q_code}",
                        max_age_days=max_age_days,
                        known_ids=known_ids,
                    )
                    stats["queries_run"] += 1
                    stats["search_posts"] += len(cards)
                    for card in cards:
                        aid = extract_activity_id(str(card.get("urn") or "") + " " + str(card.get("url") or ""))
                        key = aid or str(card.get("url") or "") or card.get("text", "")[:120]
                        card["_pool"] = f"LI-POST-{q_code}"
                        card["_track"] = q_track
                        card["_source_url"] = url
                        all_raw_posts.setdefault(key, card)
                except LinkedInPostsBlockedError as exc:
                    log.warning("linkedin_posts circuit breaker tripped on [%s]: %s", q_code, exc)
                    stats["blocked"] = True
                    stats["error"] = str(exc)
                    break
                except Exception as exc:  # noqa: BLE001
                    log.warning("linkedin_posts search [%s] failed: %s", q_code, exc)
        finally:
            ctx.close()

    if raw_dump_path is not None:
        try:
            raw_dump_path.parent.mkdir(parents=True, exist_ok=True)
            with raw_dump_path.open("w", encoding="utf-8") as fh:
                for card in all_raw_posts.values():
                    fh.write(json.dumps(card, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            log.warning("linkedin_posts raw dump write failed: %s", exc)

    now = datetime.now(timezone.utc)
    ocr_candidates = 0
    ocr_hits = 0
    for card in all_raw_posts.values():
        had_img = bool(card.get("images"))
        job = post_dict_to_raw_job(
            card,
            search_pool=str(card.get("_pool") or "LI-POSTS"),
            default_track=str(card.get("_track") or "FullStack"),
            max_age_days=max_age_days,
            now=now,
            enable_ocr=True,
        )
        if job is None or job.board_job_id in seen_job_ids:
            continue
        if had_img:
            ocr_candidates += 1
            if "OCR Image Email:" in (job.description or ""):
                ocr_hits += 1
        seen_job_ids.add(job.board_job_id)
        raw_jobs.append(job)

    stats["unique_raw_posts"] = len(all_raw_posts)
    stats["hiring_jobs"] = len(raw_jobs)
    stats["ocr_image_posts"] = ocr_candidates
    stats["ocr_emails_found"] = ocr_hits
    return raw_jobs, stats
