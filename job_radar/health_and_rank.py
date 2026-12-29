"""Live link health checker & dynamic priority ranker for Job Radar."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlparse

import requests

from job_radar.storage import JobStore

_MARKET_BONUS: dict[str, float] = {
    "intl_remote": 100.0,
    "tier1_direct_intl": 100.0,
    "agency": 95.0,
    "india_backup": 40.0,
}

_VERIFIED_HR_SOURCES: frozenset[str] = frozenset(
    {"WEB_HR_FOUND", "SITE_HR_EXTRACTED", "JD_EXTRACTED"}
)

_EXPIRED_TEXT_MARKERS: tuple[str, ...] = (
    "job is no longer available",
    "position has been filled",
    "this job has expired",
    "no longer accepting applications",
    "job posting has closed",
    "listing has expired",
)

_MAX_PREVIEW_BYTES = 4096

_DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _parse_posted_age_days(date_posted: Any) -> int | None:
    """Return age in whole days (UTC) from a date_posted string, or None if invalid."""
    if not date_posted:
        return None
    raw = str(date_posted).strip()
    if not raw:
        return None
    today = datetime.now(timezone.utc).date()
    try:
        # Handle YYYY-MM-DD prefix first (most common format in jobs table).
        if len(raw) >= 10 and raw[4] == "-" and raw[7] == "-":
            posted_date = date.fromisoformat(raw[:10])
        else:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            posted_date = dt.date()
    except ValueError:
        return None
    age = (today - posted_date).days
    return max(0, age)


def compute_priority_score(row: dict[str, Any]) -> float:
    """Compute a dynamic priority score tailored to verified-email outreach goals.

    Factors:
    - Market tier bonus: intl_remote / tier1_direct_intl (+100), agency (+95), india_backup (+40)
    - Contact quality bonus: WEB_HR_FOUND / SITE_HR_EXTRACTED / JD_EXTRACTED (+40),
      SITE_CONTACT_EXTRACTED (+20), portal-only (+0)
    - Freshness bonus: <= 2 days (+25), <= 7 days (+15), <= 14 days (+5)
    - LLM/heuristic score contribution: 0.3 * llm_score (falls back to heuristic_score)
    - MNC penalty: company_type == 'mnc' (-100)
    """
    score = 0.0

    market = str(row.get("market") or "").strip().lower()
    score += _MARKET_BONUS.get(market, 0.0)

    email_source = str(row.get("email_source") or "").strip().upper()
    if email_source in _VERIFIED_HR_SOURCES:
        score += 40.0
    elif email_source == "SITE_CONTACT_EXTRACTED":
        score += 20.0

    age_days = _parse_posted_age_days(row.get("date_posted"))
    if age_days is not None:
        if age_days <= 2:
            score += 25.0
        elif age_days <= 7:
            score += 15.0
        elif age_days <= 14:
            score += 5.0

    llm_score = row.get("llm_score")
    if llm_score is None:
        llm_score = row.get("heuristic_score")
    if llm_score is not None:
        try:
            score += 0.3 * float(llm_score)
        except (TypeError, ValueError):
            pass

    company_type = str(row.get("company_type") or "").strip().lower()
    if company_type == "mnc":
        score -= 100.0

    return round(score, 2)


def rank_opportunities(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return opportunity dicts with ``priority_score`` attached, sorted descending."""
    ranked: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["priority_score"] = compute_priority_score(item)
        ranked.append(item)
    ranked.sort(key=lambda r: r["priority_score"], reverse=True)
    return ranked


def _is_valid_http_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _read_preview_text(resp: requests.Response, max_bytes: int = _MAX_PREVIEW_BYTES) -> str:
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=1024):
        if not chunk:
            continue
        remaining = max_bytes - total
        chunks.append(chunk[:remaining])
        total += len(chunk[:remaining])
        if total >= max_bytes:
            break
    return b"".join(chunks).decode("utf-8", errors="ignore").lower()


def check_url_health(url: str, timeout: float = 4.0) -> tuple[str, int]:
    """Check whether a job URL is alive, dead, or unknown (blocked/timeout/rate-limited).

    Returns ``(status, http_code)`` where ``status`` is one of:
    - ``'alive'``: 2xx/3xx without expired-job text markers
    - ``'dead'``: 404/410 or expired-job text markers in first 4 KB
    - ``'unknown'``: timeouts, network errors, 403, 429, 5xx, invalid URL
    """
    clean_url = (url or "").strip()
    if not _is_valid_http_url(clean_url):
        return ("unknown", 0)

    need_get_fallback = False
    try:
        head_resp = requests.head(
            clean_url,
            timeout=timeout,
            allow_redirects=True,
            headers=_DEFAULT_HEADERS,
        )
        code = int(head_resp.status_code)
        if code in (404, 410):
            return ("dead", code)
        if code in (405, 403):
            need_get_fallback = True
        elif code == 429 or code >= 500:
            return ("unknown", code)
        elif 200 <= code < 400:
            return ("alive", code)
        else:
            return ("unknown", code)
    except requests.RequestException:
        return ("unknown", 0)

    if need_get_fallback:
        try:
            with requests.get(
                clean_url,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
                headers=_DEFAULT_HEADERS,
            ) as get_resp:
                code = int(get_resp.status_code)
                if code in (404, 410):
                    return ("dead", code)
                if code in (403, 429) or code >= 500:
                    return ("unknown", code)
                if 200 <= code < 400:
                    preview = _read_preview_text(get_resp, _MAX_PREVIEW_BYTES)
                    for marker in _EXPIRED_TEXT_MARKERS:
                        if marker in preview:
                            return ("dead", code)
                    return ("alive", code)
                return ("unknown", code)
        except requests.RequestException:
            return ("unknown", 0)

    return ("unknown", 0)


def check_shortlisted_links(
    store: JobStore,
    limit: int = 80,
    max_workers: int = 8,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Concurrently verify URLs for ``shortlisted`` and ``watch`` jobs.

    When ``dry_run`` is False, confirmed ``dead`` links are marked as
    ``status='rejected'`` and ``reject_reason='LINK_DEAD_AUTO'``. ``unknown``
    results (timeouts, 403, 429, WAF blocks) are never rejected.
    """
    rows = store.conn.execute(
        """
        SELECT id, title, company, job_url, job_url_direct, status
        FROM jobs
        WHERE status IN ('shortlisted', 'watch')
          AND (COALESCE(job_url_direct, '') != '' OR COALESCE(job_url, '') != '')
        ORDER BY id DESC
        LIMIT ?
        """,
        (max(0, int(limit)),),
    ).fetchall()

    targets: list[tuple[int, str, str, str]] = []
    for row in rows:
        direct = str(row["job_url_direct"] or "").strip()
        fallback = str(row["job_url"] or "").strip()
        url = direct if _is_valid_http_url(direct) else fallback
        if not _is_valid_http_url(url):
            continue
        targets.append((int(row["id"]), str(row["title"] or ""), str(row["company"] or ""), url))

    checked = 0
    alive = 0
    dead = 0
    unknown = 0
    dead_ids: list[int] = []
    dead_samples: list[dict[str, Any]] = []

    if targets:
        workers = max(1, min(int(max_workers), len(targets)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(check_url_health, url): (job_id, title, company, url)
                for job_id, title, company, url in targets
            }
            for fut in as_completed(future_map):
                job_id, title, company, url = future_map[fut]
                try:
                    status, http_code = fut.result()
                except Exception:
                    status, http_code = ("unknown", 0)

                checked += 1
                if status == "alive":
                    alive += 1
                elif status == "dead":
                    dead += 1
                    dead_ids.append(job_id)
                    if len(dead_samples) < 10:
                        dead_samples.append(
                            {
                                "id": job_id,
                                "title": title,
                                "company": company,
                                "url": url,
                                "http_code": http_code,
                            }
                        )
                else:
                    unknown += 1

    marked_rejected = 0
    if not dry_run and dead_ids:
        store.conn.executemany(
            "UPDATE jobs SET status = 'rejected', reject_reason = 'LINK_DEAD_AUTO' WHERE id = ?",
            [(job_id,) for job_id in dead_ids],
        )
        store.conn.commit()
        marked_rejected = len(dead_ids)

    return {
        "checked": checked,
        "alive": alive,
        "dead": dead,
        "unknown": unknown,
        "marked_rejected": marked_rejected,
        "dead_samples": dead_samples,
    }
