"""Dynamic ATS Search Dorking & Self-Expanding Board Poller.

Discovers public ATS career boards via polite search-engine HTML dorking,
persists them into ``data/discovered_ats_boards.json`` (deduped by
``(platform, slug)``), and polls public ATS JSON APIs concurrently into
normalized :class:`job_radar.models.RawJob` instances.

Supported platforms for URL/slug extraction:
- ``ashby`` (``jobs.ashbyhq.com/{slug}``)
- ``greenhouse`` (``boards.greenhouse.io/{slug}``, ``job-boards.greenhouse.io/{slug}``)
- ``lever`` (``jobs.lever.co/{slug}``)
- ``workable`` (``apply.workable.com/{slug}``)
- ``teamtailor`` (``{slug}.teamtailor.com`` or ``jobs.teamtailor.com/{slug}``)
- ``recruitee`` (``{slug}.recruitee.com``)
- ``pinpointhq`` (``{slug}.pinpointhq.com``)

Supported platforms for public JSON API polling:
- ``greenhouse``: ``https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true``
- ``lever``: ``https://api.lever.co/v0/postings/{slug}?mode=json``
- ``ashby``: ``https://api.ashbyhq.com/posting-api/job-board/{slug}``
- ``workable``: ``https://apply.workable.com/api/v3/accounts/{slug}/jobs``
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

from job_radar.config import DATA_DIR
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key

log = logging.getLogger(__name__)

DEFAULT_BOARDS_PATH = DATA_DIR / "discovered_ats_boards.json"

SUPPORTED_PLATFORMS: tuple[str, ...] = (
    "ashby",
    "greenhouse",
    "lever",
    "workable",
    "teamtailor",
    "recruitee",
    "pinpointhq",
)

POLLABLE_PLATFORMS: tuple[str, ...] = ("greenhouse", "lever", "ashby", "workable")

DEFAULT_USER_AGENTS: tuple[str, ...] = (
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (X11; Linux x86_64; rv:129.0) Gecko/20100101 Firefox/129.0"
    ),
)

DEFAULT_DORK_QUERIES: tuple[str, ...] = (
    'site:jobs.ashbyhq.com ("Next.js" OR "NestJS" OR "TypeScript") "remote"',
    'site:jobs.ashbyhq.com ("React" OR "Node.js") "remote"',
    'site:boards.greenhouse.io ("Next.js" OR "NestJS" OR "TypeScript") "remote"',
    'site:boards.greenhouse.io ("React" OR "Node.js") "remote"',
    'site:jobs.lever.co ("Next.js" OR "NestJS" OR "TypeScript") "remote"',
    'site:jobs.lever.co ("React" OR "Node.js") "remote"',
    'site:apply.workable.com ("Next.js" OR "NestJS" OR "TypeScript" OR "React" OR "Node.js") "remote"',
    'site:jobs.teamtailor.com ("Next.js" OR "NestJS" OR "TypeScript" OR "React" OR "Node.js") "remote"',
)

_RESERVED_SLUGS: frozenset[str] = frozenset(
    {
        "",
        "www",
        "api",
        "app",
        "embed",
        "jobs",
        "careers",
        "boards",
        "board",
        "postings",
        "posting-api",
        "job-board",
        "accounts",
        "widget",
        "v1",
        "v2",
        "v3",
        "static",
        "assets",
        "cdn",
        "help",
        "docs",
        "blog",
        "status",
        "support",
        "login",
        "auth",
        "en",
        "es",
        "fr",
        "de",
    }
)

_SLUG_CLEAN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,120}$", re.IGNORECASE)

_DDG_CAPTCHA_MARKERS: tuple[str, ...] = (
    "anomaly-modal",
    "bots use duckduckgo too",
    "please complete the following challenge",
    "g-recaptcha",
    "hcaptcha",
)

_REMOTE_RE = re.compile(r"\b(remote|anywhere|worldwide|distributed|telecommut)\b", re.IGNORECASE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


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


def _slug_to_company_name(slug: str) -> str:
    parts = re.split(r"[-_.]+", (slug or "").strip())
    return " ".join(p.capitalize() for p in parts if p) or slug


def _clean_slug(raw_slug: str) -> str:
    slug = unquote((raw_slug or "").strip()).strip("/").lower()
    if not slug or slug in _RESERVED_SLUGS:
        return ""
    if not _SLUG_CLEAN_RE.match(slug):
        return ""
    return slug


def extract_ats_slug(url: str) -> tuple[str, str]:
    """Extract ``(platform, slug)`` from a public ATS URL.

    Returns ``("", "")`` if the URL does not match a supported ATS board.
    """
    raw = (url or "").strip()
    if not raw:
        return ("", "")
    if "://" not in raw:
        raw = f"https://{raw.lstrip('/')}"
    try:
        parsed = urlparse(raw)
    except Exception:  # noqa: BLE001
        return ("", "")

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return ("", "")

    parts = [p for p in parsed.path.split("/") if p]

    # Ashby
    if host == "jobs.ashbyhq.com":
        if parts:
            slug = _clean_slug(parts[0])
            if slug:
                return ("ashby", slug)
    elif host == "api.ashbyhq.com":
        if len(parts) >= 3 and parts[0] == "posting-api" and parts[1] == "job-board":
            slug = _clean_slug(parts[2])
            if slug:
                return ("ashby", slug)

    # Greenhouse
    elif host in ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"):
        if parts:
            # Handle /embed/job_board?for=<slug>
            if parts[0] == "embed":
                qs_for = parse_qs(parsed.query).get("for") or []
                if qs_for:
                    slug = _clean_slug(qs_for[0])
                    if slug:
                        return ("greenhouse", slug)
            else:
                slug = _clean_slug(parts[0])
                if slug:
                    return ("greenhouse", slug)
    elif host == "boards-api.greenhouse.io":
        if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "boards":
            slug = _clean_slug(parts[2])
            if slug:
                return ("greenhouse", slug)

    # Lever
    elif host in ("jobs.lever.co", "jobs.eu.lever.co"):
        if parts:
            slug = _clean_slug(parts[0])
            if slug:
                return ("lever", slug)
    elif host == "api.lever.co":
        if len(parts) >= 3 and parts[0] == "v0" and parts[1] == "postings":
            slug = _clean_slug(parts[2])
            if slug:
                return ("lever", slug)

    # Workable
    elif host == "apply.workable.com":
        if len(parts) >= 4 and parts[0] == "api" and parts[2] == "accounts":
            slug = _clean_slug(parts[3])
            if slug:
                return ("workable", slug)
        elif len(parts) >= 5 and parts[0] == "api" and parts[2] == "widget" and parts[3] == "accounts":
            slug = _clean_slug(parts[4])
            if slug:
                return ("workable", slug)
        elif parts:
            slug = _clean_slug(parts[0])
            if slug:
                return ("workable", slug)

    # Teamtailor
    elif host == "jobs.teamtailor.com":
        if parts:
            slug = _clean_slug(parts[0])
            if slug:
                return ("teamtailor", slug)
    elif host.endswith(".teamtailor.com"):
        sub = host[: -len(".teamtailor.com")]
        if sub and "." not in sub:
            slug = _clean_slug(sub)
            if slug:
                return ("teamtailor", slug)

    # Recruitee
    elif host.endswith(".recruitee.com"):
        sub = host[: -len(".recruitee.com")]
        if sub and "." not in sub:
            slug = _clean_slug(sub)
            if slug:
                return ("recruitee", slug)

    # PinpointHQ
    elif host.endswith(".pinpointhq.com"):
        sub = host[: -len(".pinpointhq.com")]
        if sub and "." not in sub:
            slug = _clean_slug(sub)
            if slug:
                return ("pinpointhq", slug)

    return ("", "")


def _canonical_board_url(platform: str, slug: str) -> str:
    if platform == "ashby":
        return f"https://jobs.ashbyhq.com/{slug}"
    if platform == "greenhouse":
        return f"https://boards.greenhouse.io/{slug}"
    if platform == "lever":
        return f"https://jobs.lever.co/{slug}"
    if platform == "workable":
        return f"https://apply.workable.com/{slug}"
    if platform == "teamtailor":
        return f"https://{slug}.teamtailor.com"
    if platform == "recruitee":
        return f"https://{slug}.recruitee.com"
    if platform == "pinpointhq":
        return f"https://{slug}.pinpointhq.com"
    return ""


def _resolve_boards_path(path: str | Path | None) -> Path:
    if path is None:
        return DEFAULT_BOARDS_PATH
    return Path(path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False, sort_keys=False)
            f.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_board_record(raw: dict[str, Any]) -> dict[str, Any] | None:
    platform = str(raw.get("platform") or raw.get("ats") or "").strip().lower()
    slug = str(raw.get("slug") or "").strip().lower()
    url = str(raw.get("url") or "").strip()

    if (not platform or not slug) and url:
        extracted_platform, extracted_slug = extract_ats_slug(url)
        platform = platform or extracted_platform
        slug = slug or extracted_slug

    slug = _clean_slug(slug)
    if platform not in SUPPORTED_PLATFORMS or not slug:
        return None

    return {
        "platform": platform,
        "slug": slug,
        "company": str(raw.get("company") or _slug_to_company_name(slug)).strip(),
        "url": url or _canonical_board_url(platform, slug),
        "source": str(raw.get("source") or "unknown").strip(),
        "discovered_at": str(raw.get("discovered_at") or _utc_now_iso()).strip(),
        "last_polled_at": str(raw.get("last_polled_at") or "").strip(),
    }


def load_discovered_boards(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load discovered ATS boards from JSON file.

    Returns an empty list if the file does not exist or cannot be parsed.
    """
    target = _resolve_boards_path(path)
    if not target.exists():
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("Failed to load discovered ATS boards from %s: %s", target, exc)
        return []

    if isinstance(data, dict):
        items = data.get("boards") or []
    elif isinstance(data, list):
        items = data
    else:
        return []

    seen: set[tuple[str, str]] = set()
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rec = _normalize_board_record(item)
        if not rec:
            continue
        key = (rec["platform"], rec["slug"])
        if key in seen:
            continue
        seen.add(key)
        result.append(rec)
    return result


def register_discovered_boards(
    boards: list[dict[str, Any]],
    path: str | Path | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Merge and deduplicate ``boards`` into ``path`` atomically.

    Preserves existing ``source``, ``discovered_at``, and ``last_polled_at``
    metadata when a board already exists (only updating ``last_polled_at`` if
    the incoming record supplies a non-empty value).

    Returns ``(merged_boards, newly_added_count)``.
    """
    target = _resolve_boards_path(path)
    existing = load_discovered_boards(target)
    merged_map: dict[tuple[str, str], dict[str, Any]] = {
        (b["platform"], b["slug"]): dict(b) for b in existing
    }
    added = 0

    for item in boards or []:
        if not isinstance(item, dict):
            continue
        rec = _normalize_board_record(item)
        if not rec:
            continue
        key = (rec["platform"], rec["slug"])
        if key not in merged_map:
            merged_map[key] = rec
            added += 1
        else:
            cur = merged_map[key]
            # Preserve existing source, discovered_at, last_polled_at unless blank
            if not cur.get("source") and rec.get("source"):
                cur["source"] = rec["source"]
            if not cur.get("discovered_at") and rec.get("discovered_at"):
                cur["discovered_at"] = rec["discovered_at"]
            if rec.get("last_polled_at"):
                cur["last_polled_at"] = rec["last_polled_at"]
            if not cur.get("url") and rec.get("url"):
                cur["url"] = rec["url"]
            if item.get("company") and (
                not cur.get("company") or cur["company"] == _slug_to_company_name(cur["slug"])
            ):
                cur["company"] = str(item["company"]).strip()

    merged_list = sorted(merged_map.values(), key=lambda b: (b["platform"], b["slug"]))
    _atomic_write_json(target, merged_list)
    return merged_list, added


def _unwrap_ddg_url(href: str) -> str:
    """Resolve DuckDuckGo redirect links (``/l/?uddg=...``) into target URLs."""
    raw = (href or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = f"https:{raw}"
    if "duckduckgo.com/l/" in raw or raw.startswith("/l/?"):
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg and uddg[0]:
            return unquote(uddg[0]).strip()
    return raw


def _parse_ddg_html_for_boards(
    html: str,
    max_results: int = 15,
    source: str = "ddg_dork",
) -> list[dict[str, Any]]:
    """Extract unique supported ATS boards from DuckDuckGo HTML search results."""
    if not html:
        return []
    low = html.lower()
    if any(marker in low for marker in _DDG_CAPTCHA_MARKERS):
        log.warning("DuckDuckGo HTML returned a bot/CAPTCHA challenge; aborting query without bypass.")
        return []

    soup = BeautifulSoup(html, "html.parser")
    seen: set[tuple[str, str]] = set()
    discovered: list[dict[str, Any]] = []
    now_iso = _utc_now_iso()

    # Prefer result anchors; fall back to all anchors if markup differs
    anchors = soup.select("a.result__a, a.result__url, h2.result__title a")
    if not anchors:
        anchors = soup.find_all("a", href=True)

    for a in anchors:
        href = a.get("href") or ""
        target_url = _unwrap_ddg_url(href)
        platform, slug = extract_ats_slug(target_url)
        if not platform or not slug:
            continue
        key = (platform, slug)
        if key in seen:
            continue
        seen.add(key)
        discovered.append(
            {
                "platform": platform,
                "slug": slug,
                "company": _slug_to_company_name(slug),
                "url": _canonical_board_url(platform, slug),
                "source": source,
                "discovered_at": now_iso,
                "last_polled_at": "",
            }
        )
        if len(discovered) >= max_results:
            break

    return discovered


def dork_ats_boards(
    queries: list[str] | tuple[str, ...] | None = None,
    max_results_per_query: int = 15,
    timeout: float = 6.0,
    min_delay: float = 0.8,
    max_delay: float = 1.8,
) -> list[dict[str, Any]]:
    """Discover public ATS boards via DuckDuckGo HTML search.

    Uses polite jitter and rotating User-Agent headers. Never attempts CAPTCHA
    bypass; returns an empty list (or results gathered so far) gracefully on
    HTTP errors, 403/429 rate-limits, challenges, or network failures.
    """
    query_list = list(queries) if queries is not None else list(DEFAULT_DORK_QUERIES)
    if not query_list:
        return []

    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    session = requests.Session()

    for idx, q in enumerate(query_list):
        if idx > 0 and max_delay > 0:
            time.sleep(random.uniform(max(0.0, min_delay), max(min_delay, max_delay)))

        headers = {
            "User-Agent": random.choice(DEFAULT_USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        try:
            resp = session.get(
                "https://html.duckduckgo.com/html/",
                params={"q": q},
                headers=headers,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("DDG dork request failed for %r: %s", q, exc)
            continue

        if resp.status_code in (403, 429):
            log.warning("DDG dork rate-limited/blocked (HTTP %s); stopping dork sweep.", resp.status_code)
            break
        if resp.status_code != 200:
            log.warning("DDG dork returned HTTP %s for %r", resp.status_code, q)
            continue

        for board in _parse_ddg_html_for_boards(resp.text, max_results=max_results_per_query):
            key = (board["platform"], board["slug"])
            if key not in seen:
                seen.add(key)
                out.append(board)

    return out


def _parse_greenhouse_jobs(slug: str, company: str, payload: Any) -> list[RawJob]:
    if not isinstance(payload, dict):
        return []
    out: list[RawJob] = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        loc_obj = item.get("location") or {}
        loc = str(loc_obj.get("name") or "").strip() if isinstance(loc_obj, dict) else str(loc_obj).strip()
        desc = _html_to_text(str(item.get("content") or ""))
        jurl = str(item.get("absolute_url") or "").strip()
        is_rem = bool(_REMOTE_RE.search(f"{loc} {title}"))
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
                market="intl_remote",
                source_priority=3,
            )
        )
    return out


def _parse_lever_jobs(slug: str, company: str, payload: Any) -> list[RawJob]:
    if not isinstance(payload, list):
        return []
    out: list[RawJob] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        title = str(item.get("text") or "").strip()
        if not title:
            continue
        cats = item.get("categories") or {}
        loc = str(cats.get("location") or "").strip() if isinstance(cats, dict) else ""
        work_type = str(item.get("workplaceType") or "").lower()
        is_rem = work_type == "remote" or bool(_REMOTE_RE.search(loc))
        desc_parts = [
            _html_to_text(str(item.get("description") or "")),
            str(item.get("descriptionPlain") or "").strip(),
        ]
        desc = "\n".join(p for p in desc_parts if p).strip()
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
                description=desc,
                salary_text="",
                search_pool=f"ATS-LV-{slug[:12].upper()}",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                market="intl_remote",
                source_priority=3,
            )
        )
    return out


def _parse_ashby_jobs(slug: str, company: str, payload: Any) -> list[RawJob]:
    if not isinstance(payload, dict):
        return []
    out: list[RawJob] = []
    for item in payload.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        loc = str(item.get("location") or "").strip()
        is_rem = bool(item.get("isRemote")) or bool(_REMOTE_RE.search(loc))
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
                market="intl_remote",
                source_priority=3,
            )
        )
    return out


def _parse_workable_jobs(slug: str, company: str, payload: Any) -> list[RawJob]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("results") or payload.get("jobs") or []
    out: list[RawJob] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        loc_obj = item.get("location") or {}
        if isinstance(loc_obj, dict):
            loc_parts = [
                str(loc_obj.get("city") or "").strip(),
                str(loc_obj.get("country") or "").strip(),
            ]
        else:
            loc_parts = [
                str(item.get("city") or "").strip(),
                str(item.get("country") or "").strip(),
            ]
        loc = ", ".join(p for p in loc_parts if p)
        is_rem = bool(item.get("remote") or item.get("telecommuting")) or "remote" in loc.lower()
        shortcode = str(item.get("shortcode") or item.get("id") or "").strip()
        jurl = str(
            item.get("url")
            or item.get("application_url")
            or (f"https://apply.workable.com/{slug}/j/{shortcode}/" if shortcode else "")
        ).strip()
        desc = _html_to_text(str(item.get("description") or ""))
        out.append(
            RawJob(
                site="ats",
                board_job_id=f"wb:{slug}:{shortcode}",
                title=title,
                company=company,
                location=f"{loc} (Remote)" if is_rem and loc and "remote" not in loc.lower() else (loc or ("Remote" if is_rem else "Global")),
                is_remote=is_rem,
                date_posted=_iso_or_rfc_to_date(item.get("published") or item.get("published_on")),
                job_url=jurl,
                job_url_direct=jurl,
                company_url="",
                company_url_direct="",
                description=desc,
                salary_text="",
                search_pool=f"ATS-WB-{slug[:12].upper()}",
                role_track=_infer_role_track(title),
                dedupe_key=build_dedupe_key(title, company, loc or "remote", is_rem),
                market="intl_remote",
                source_priority=3,
            )
        )
    return out


def _poll_single_board(board: dict[str, Any], timeout: float) -> list[RawJob]:
    platform = str(board.get("platform") or board.get("ats") or "").strip().lower()
    slug = _clean_slug(str(board.get("slug") or ""))
    company = str(board.get("company") or _slug_to_company_name(slug)).strip()
    if platform not in POLLABLE_PLATFORMS or not slug:
        return []

    headers = {
        "User-Agent": random.choice(DEFAULT_USER_AGENTS),
        "Accept": "application/json",
    }

    try:
        if platform == "greenhouse":
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code != 200:
                log.debug("Greenhouse %s returned HTTP %s", slug, resp.status_code)
                return []
            return _parse_greenhouse_jobs(slug, company, resp.json())

        if platform == "lever":
            url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code != 200:
                log.debug("Lever %s returned HTTP %s", slug, resp.status_code)
                return []
            return _parse_lever_jobs(slug, company, resp.json())

        if platform == "ashby":
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code != 200:
                log.debug("Ashby %s returned HTTP %s", slug, resp.status_code)
                return []
            return _parse_ashby_jobs(slug, company, resp.json())

        if platform == "workable":
            url = f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"
            resp = requests.post(
                url,
                json={"query": "", "location": [], "department": [], "worktype": [], "remote": []},
                headers=headers,
                timeout=timeout,
            )
            if resp.status_code != 200:
                log.debug("Workable %s returned HTTP %s", slug, resp.status_code)
                return []
            return _parse_workable_jobs(slug, company, resp.json())
    except Exception as exc:  # noqa: BLE001
        log.debug("Error polling %s/%s: %s", platform, slug, exc)
        return []

    return []


def poll_discovered_ats_jobs(
    boards: list[dict[str, Any]],
    timeout: float = 6.0,
    max_workers: int = 6,
) -> list[RawJob]:
    """Poll public JSON APIs for discovered ATS boards concurrently.

    Returns normalized :class:`RawJob` instances across all responsive boards.
    Boards that return HTTP errors, non-JSON, or time out are skipped cleanly.
    """
    pollable = [
        b
        for b in (boards or [])
        if isinstance(b, dict)
        and str(b.get("platform") or b.get("ats") or "").strip().lower() in POLLABLE_PLATFORMS
        and _clean_slug(str(b.get("slug") or ""))
    ]
    if not pollable:
        return []

    workers = max(1, min(int(max_workers), len(pollable)))
    all_jobs: list[RawJob] = []
    seen_ids: set[str] = set()

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(_poll_single_board, b, timeout): b for b in pollable}
        for future in as_completed(future_map):
            try:
                jobs = future.result()
            except Exception as exc:  # noqa: BLE001
                board = future_map[future]
                log.debug("Worker exception for %s/%s: %s", board.get("platform"), board.get("slug"), exc)
                continue
            for job in jobs:
                if job.board_job_id and job.board_job_id in seen_ids:
                    continue
                if job.board_job_id:
                    seen_ids.add(job.board_job_id)
                all_jobs.append(job)

    return all_jobs


def run_dynamic_ats_discovery(
    boards_path: str | Path | None = None,
    dork: bool = True,
    max_poll: int = 30,
    queries: list[str] | tuple[str, ...] | None = None,
    timeout: float = 6.0,
    max_workers: int = 6,
) -> tuple[list[RawJob], dict[str, Any]]:
    """Run end-to-end ATS board discovery, persistence, and polling.

    Returns ``(raw_jobs, stats_dict)``.
    """
    target = _resolve_boards_path(boards_path)
    stats: dict[str, Any] = {
        "boards_path": str(target),
        "dork_enabled": bool(dork),
        "boards_discovered": 0,
        "boards_new": 0,
        "boards_total": 0,
        "boards_polled": 0,
        "jobs_found": 0,
    }

    if dork:
        discovered = dork_ats_boards(queries=queries, timeout=timeout)
        stats["boards_discovered"] = len(discovered)
        merged, added = register_discovered_boards(discovered, path=target)
        stats["boards_new"] = added
        boards = merged
    else:
        boards = load_discovered_boards(path=target)

    stats["boards_total"] = len(boards)

    # Prioritize pollable boards that were never polled or polled longest ago
    pollable = [b for b in boards if b.get("platform") in POLLABLE_PLATFORMS]
    pollable.sort(key=lambda b: (b.get("last_polled_at") or "", b.get("discovered_at") or ""))
    to_poll = pollable[: max(0, int(max_poll))]
    stats["boards_polled"] = len(to_poll)

    jobs = poll_discovered_ats_jobs(to_poll, timeout=timeout, max_workers=max_workers) if to_poll else []
    stats["jobs_found"] = len(jobs)

    if to_poll:
        now_iso = _utc_now_iso()
        updates = [dict(b, last_polled_at=now_iso) for b in to_poll]
        register_discovered_boards(updates, path=target)

    return jobs, stats
