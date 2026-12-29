"""Rate-limit-safe native LinkedIn connector with pluggable guest/Voyager transports.

Two Stage-1/Stage-2 transports produce identical `RawJob` rows:

* ``guest``   - public ``jobs-guest`` HTML endpoints via ``curl_cffi`` (TLS
  impersonation) with proxy support. No account is ever used.
* ``voyager`` - LinkedIn's internal JSON API using the user's own browser session
  cookies (``li_at`` + ``JSESSIONID`` -> ``csrf-token``). Fewer requests and richer
  job data (description, remote/workplace type, offsite apply URL). Used only when
  session cookies are supplied; proxies are intentionally NOT applied to an
  authenticated session so the cookie is always presented from the same network.

Both transports share a per-run circuit breaker: the first 429/403/999/authwall
response blocks LinkedIn for the remainder of the run instead of retrying into a
ban.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from bs4 import BeautifulSoup
from curl_cffi import requests as cf_requests

from job_radar.config import (
    DATA_DIR,
    LINKEDIN_DETAIL_JITTER_SEC,
    LINKEDIN_GUEST_HOSTS,
    LINKEDIN_GUEST_MAX_BACKOFF_SEC,
    LINKEDIN_GUEST_MAX_CONSECUTIVE_429,
    LINKEDIN_GUEST_MIN_BACKOFF_SEC,
    LINKEDIN_GUEST_RESULT_CEILING,
    LINKEDIN_SEARCH_JITTER_SEC,
    LINKEDIN_SESSION_FILE,
    LINKEDIN_VOYAGER_PAGE_SIZE,
    RunConfig,
)
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key

log = logging.getLogger(__name__)

_BASE_URL = "https://www.linkedin.com"
_GUEST_SEARCH_PATH = "/jobs/search"
_GUEST_SEARCH_API_PATH = "/jobs-guest/jobs/api/seeMoreJobPostings/search"
_GUEST_JOB_PATH = "/jobs/view/{job_id}"
_GUEST_DETAIL_API_PATH = "/jobs-guest/jobs/api/jobPosting/{job_id}"
_VOYAGER_CARDS_URL = f"{_BASE_URL}/voyager/api/voyagerJobsDashJobCards"
_VOYAGER_DETAIL_URL = f"{_BASE_URL}/voyager/api/jobs/jobPostings/{{job_id}}"
_GUEST_PROFILE_DIR = DATA_DIR / "linkedin_guest_profile"
_GUEST_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# These decoration/version strings drift over time; keep them in one place.
_VOYAGER_CARDS_DECORATION = "com.linkedin.voyager.dash.deco.jobs.search.JobSearchCardsCollection-220"
_VOYAGER_DETAIL_DECORATION = "com.linkedin.voyager.deco.jobs.web.shared.WebFullJobPosting-65"

_GUEST_HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "referer": f"{_BASE_URL}/jobs/search/",
}

_BLOCK_MARKERS = (
    "authwall",
    "checkpoint/challenge",
    "security verification",
    "verify you are human",
    "csrf check failed",
    "linkedin: log in or sign up",
    "sign in to view more jobs",
)

# Per-run circuit breaker state (reset by `run_scrape` at the start of every run).
_LINKEDIN_BLOCKED: str | None = None
_SHARED_LINKEDIN_CLIENT: "LinkedInClient | None" = None
_GUEST_LAST_REQUEST_TS: float = 0.0
_GUEST_CONSECUTIVE_429: int = 0
_GUEST_TOTAL_BLOCKS: int = 0
_GUEST_BACKOFF_LEVEL: int = 0
_GUEST_HOST_COOLDOWN_UNTIL: dict[str, float] = {}


class LinkedInBlockedError(RuntimeError):
    """Raised internally when LinkedIn answers with a rate-limit/challenge wall."""


def reset_linkedin_circuit() -> None:
    """Clear the per-run LinkedIn circuit breaker and guest rate-limit state."""
    global _LINKEDIN_BLOCKED, _GUEST_CONSECUTIVE_429, _GUEST_TOTAL_BLOCKS, _GUEST_BACKOFF_LEVEL
    _LINKEDIN_BLOCKED = None
    _GUEST_CONSECUTIVE_429 = 0
    _GUEST_TOTAL_BLOCKS = 0
    _GUEST_BACKOFF_LEVEL = 0
    _GUEST_HOST_COOLDOWN_UNTIL.clear()


def close_linkedin_clients() -> None:
    """Close the cached logged-out guest browser (called at end of a CLI run)."""
    global _SHARED_LINKEDIN_CLIENT
    if _SHARED_LINKEDIN_CLIENT is not None:
        try:
            _SHARED_LINKEDIN_CLIENT.close()
        finally:
            _SHARED_LINKEDIN_CLIENT = None


def is_linkedin_blocked() -> bool:
    return _LINKEDIN_BLOCKED is not None


def _mark_blocked(message: str) -> str:
    global _LINKEDIN_BLOCKED
    if _LINKEDIN_BLOCKED is None:
        _LINKEDIN_BLOCKED = message
        log.warning("LinkedIn circuit breaker tripped: %s", message)
    return _LINKEDIN_BLOCKED


def _html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()


def _epoch_to_date_str(epoch_val: Any) -> str:
    try:
        sec = float(epoch_val)
    except (TypeError, ValueError):
        return ""
    if sec <= 0:
        return ""
    if sec > 1e12:
        sec /= 1000.0
    return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%d")


def _looks_like_salary(text: str) -> bool:
    low = (text or "").lower()
    return any(tok in low for tok in ("₹", "$", "€", "£", "lpa", "/yr", "per year", "a year", "yearly", "monthly", "per month"))


# ---------------------------------------------------------------------------
# Session cookies + transport selection
# ---------------------------------------------------------------------------


def _normalize_cookies(data: dict[str, Any]) -> dict[str, str] | None:
    li_at = str(
        data.get("li_at")
        or data.get("LI_AT")
        or data.get("linkedin_li_at")
        or data.get("liAt")
        or ""
    ).strip()
    jsession = str(
        data.get("JSESSIONID")
        or data.get("jsessionid")
        or data.get("jsession")
        or data.get("JSESSION_ID")
        or ""
    ).strip()
    if not li_at:
        return None
    user_agent = str(data.get("user_agent") or data.get("userAgent") or "").strip()
    # JSESSIONID may be omitted; `_build_client` bootstraps it from linkedin.com.
    cookies = {"li_at": li_at, "JSESSIONID": jsession.strip('"')}
    if user_agent:
        cookies["user_agent"] = user_agent
    return cookies


def _read_cookies_json(path: Path) -> dict[str, str] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read LinkedIn cookies file %s: %s", path, type(exc).__name__)
        return None
    if not isinstance(raw, dict):
        return None
    return _normalize_cookies(raw)


def load_linkedin_cookies(config: RunConfig) -> dict[str, str] | None:
    """Load LinkedIn session cookies (li_at + JSESSIONID) from file or env vars."""
    if config.linkedin_cookies_file:
        cookies = _read_cookies_json(Path(config.linkedin_cookies_file).expanduser())
        if cookies is None:
            log.warning("LinkedIn cookies file %s is missing or incomplete.", config.linkedin_cookies_file)
        return cookies

    env_li = os.environ.get("LINKEDIN_LI_AT", "").strip()
    env_js = os.environ.get("LINKEDIN_JSESSIONID", "").strip()
    if env_li:
        normalized = _normalize_cookies({"li_at": env_li, "JSESSIONID": env_js})
        if normalized:
            env_ua = os.environ.get("LINKEDIN_USER_AGENT", "").strip()
            if env_ua:
                normalized["user_agent"] = env_ua
            return normalized

    if LINKEDIN_SESSION_FILE.exists():
        return _read_cookies_json(LINKEDIN_SESSION_FILE)
    return None


def resolve_linkedin_transport(config: RunConfig) -> tuple[str, dict[str, str] | None]:
    """Return (`guest`|`voyager`, cookies-or-None) for this run."""
    mode = (config.linkedin_transport or "auto").lower().strip()
    cookies = load_linkedin_cookies(config)
    if mode == "voyager":
        if cookies is None:
            log.warning("Voyager transport requested but no LinkedIn session cookies found; falling back to guest.")
            return "guest", None
        return "voyager", cookies
    if mode == "guest":
        return "guest", None
    # auto
    if cookies is not None:
        return "voyager", cookies
    return "guest", None


def _voyager_headers(cookies: dict[str, str]) -> dict[str, str]:
    jsession = cookies["JSESSIONID"].strip('"')
    headers = {
        "accept": "application/vnd.linkedin.normalized+json+2.1",
        "accept-language": "en-US,en;q=0.9",
        "csrf-token": jsession,
        "x-restli-protocol-version": "2.0.0",
        "x-li-lang": "en_US",
        "referer": f"{_BASE_URL}/jobs/search/",
        "cookie": f'li_at={cookies["li_at"]}; JSESSIONID="{jsession}"',
    }
    if cookies.get("user_agent"):
        headers["user-agent"] = cookies["user_agent"]
    return headers


@dataclass
class LinkedInClient:
    session: Any
    transport: str
    cookies: dict[str, str] | None = None
    playwright: Any = None
    browser: Any = None
    context: Any = None
    page: Any = None
    proxy: str = ""
    host_cursor: int = 0
    requests_made: int = 0

    def close(self) -> None:
        for attr in ("page", "context", "browser"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)
        if self.playwright is not None:
            try:
                self.playwright.stop()
            except Exception:  # noqa: BLE001
                pass
            self.playwright = None
        if self.session is not None:
            try:
                self.session.close()
            except Exception:  # noqa: BLE001
                pass
            self.session = None


def _bootstrap_jsessionid(li_at: str, user_agent: str = "") -> str:
    """Open a throwaway session with li_at and read the JSESSIONID LinkedIn issues."""
    probe = cf_requests.Session(impersonate="chrome")
    try:
        if user_agent:
            probe.headers.update({"user-agent": user_agent})
        probe.cookies.set("li_at", li_at, domain=".www.linkedin.com")
        probe.get(f"{_BASE_URL}/feed/", timeout=25)
        for c in probe.cookies.jar:
            if c.name.upper() == "JSESSIONID" and c.value:
                return str(c.value).strip('"')
    except Exception as exc:  # noqa: BLE001
        log.warning("LinkedIn JSESSIONID bootstrap failed: %s", type(exc).__name__)
        return ""
    finally:
        try:
            probe.close()
        except Exception:  # noqa: BLE001
            pass
    return ""


def _build_client(config: RunConfig) -> LinkedInClient:
    """Open a LinkedIn session for the resolved transport."""
    transport, cookies = resolve_linkedin_transport(config)
    session = cf_requests.Session(impersonate="chrome")
    if transport == "voyager" and cookies is not None:
        if not cookies.get("JSESSIONID"):
            jsession = _bootstrap_jsessionid(cookies["li_at"], cookies.get("user_agent", ""))
            if jsession:
                cookies = {**cookies, "JSESSIONID": jsession}
            else:
                log.warning("Could not obtain a LinkedIn JSESSIONID; the session cookie may be expired.")
        session.headers.update(_voyager_headers(cookies))
        log.info("LinkedIn transport: voyager (authenticated session, no proxy rotation)")
        return LinkedInClient(session=session, transport="voyager", cookies=cookies)

    # Guest transport: public logged-out pages in a clean Chromium profile that
    # never receives the user's LinkedIn cookies.
    chosen_proxy = ""
    if config.proxies:
        chosen_proxy = random.choice(config.proxies)
        session.proxies = {"http": chosen_proxy, "https": chosen_proxy}
    session.headers.update(_GUEST_HEADERS)
    client = LinkedInClient(session=session, transport="guest", cookies=None, proxy=chosen_proxy)
    log.info(
        "LinkedIn transport: guest (logged-out public browser, %s)",
        "proxy configured" if chosen_proxy else "no account cookies",
    )
    return client


def _navigate_guest_page(
    client: LinkedInClient,
    path: str,
    *,
    wait_selector: str = "",
    pacing_range: tuple[float, float] | None = None,
    fail_fast_on_http_error: bool = False,
) -> tuple[str, str]:
    """Navigate the logged-out browser to a LinkedIn public path with pacing/backoff.

    Returns ``(html, error)``. The browser profile is separate from the user's
    normal browser, is never logged in, and any account cookie is removed
    before launch, so no LinkedIn session is ever attached to these requests.
    """
    global _GUEST_CONSECUTIVE_429, _GUEST_TOTAL_BLOCKS, _GUEST_BACKOFF_LEVEL, _GUEST_LAST_REQUEST_TS
    if client.context is None:
        client.playwright = None
        client.browser = None
        client.context = None
        client.page = None
        try:
            from playwright.sync_api import sync_playwright

            pw = sync_playwright().start()
            launch_args = [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--disable-dev-shm-usage",
            ]
            # Use the full Chromium binary (not the stripped headless shell) so
            # public search pages behave like a normal desktop browser, with a
            # fresh ephemeral context per run so tracking cookies (`bcookie`)
            # cannot accumulate and poison future runs with HTTP 999.
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": launch_args,
            }
            if client.proxy:
                launch_kwargs["proxy"] = {"server": client.proxy}
            try:
                chrome_exe = pw.chromium.executable_path
                if chrome_exe and os.path.exists(chrome_exe):
                    launch_kwargs["executable_path"] = chrome_exe
            except Exception:  # noqa: BLE001
                pass
            browser = pw.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
                user_agent=_GUEST_USER_AGENT,
            )
            client.browser = browser
            context.set_default_timeout(30000)
            client.playwright = pw
            client.context = context
            client.page = context.pages[0] if context.pages else context.new_page()
        except Exception as exc:  # noqa: BLE001
            try:
                if getattr(client, "playwright", None) is not None:
                    client.playwright.stop()
            except Exception:  # noqa: BLE001
                pass
            client.playwright = None
            return "", f"BrowserStartError: {type(exc).__name__}: {exc}"

    page = client.page
    if page is None:
        return "", "BrowserStartError: no page available"

    last_error = ""
    max_attempts = 12
    check_selector = wait_selector or "div.base-search-card"
    for attempt in range(1, max_attempts + 1):
        # Stay on one public host while it works; rotate only after a hard failure.
        now = time.time()
        host = ""
        for _ in range(len(LINKEDIN_GUEST_HOSTS)):
            candidate = LINKEDIN_GUEST_HOSTS[client.host_cursor % len(LINKEDIN_GUEST_HOSTS)]
            if _GUEST_HOST_COOLDOWN_UNTIL.get(candidate, 0.0) <= now:
                host = candidate
                break
            client.host_cursor += 1
        if not host:
            # Every host is cooling down; wait for the earliest one to expire.
            earliest = min(_GUEST_HOST_COOLDOWN_UNTIL.values()) if _GUEST_HOST_COOLDOWN_UNTIL else now
            wait_s = max(1.0, earliest - now)
            log.warning("All LinkedIn guest hosts cooling down; sleeping %.0fs", wait_s)
            time.sleep(min(wait_s, 120.0))
            continue

        # Global pacing between every public request.
        elapsed = time.time() - _GUEST_LAST_REQUEST_TS
        min_gap = random.uniform(*(pacing_range or LINKEDIN_SEARCH_JITTER_SEC))
        if elapsed < min_gap:
            time.sleep(min_gap - elapsed)

        url = f"https://{host}{path}"
        if attempt == 1:
            log.info(
                "LinkedIn guest request #%d -> https://%s%s",
                client.requests_made + 1,
                host,
                path.split("?")[0],
            )
        nav_statuses: list[int] = []

        def _on_document_response(r: Any) -> None:
            try:
                # Only the main-frame navigation counts; challenge pages load
                # third-party iframes (Google/recaptcha/protechts) that also have
                # resource_type "document" with HTTP 200 and must be ignored.
                if r.request.resource_type == "document" and r.frame == page.main_frame:
                    nav_statuses.append(int(r.status))
            except Exception:  # noqa: BLE001
                pass

        page.on("response", _on_document_response)
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:  # noqa: BLE001
            page.remove_listener("response", _on_document_response)
            _GUEST_LAST_REQUEST_TS = time.time()
            last_error = f"{type(exc).__name__}: {exc}"
            if fail_fast_on_http_error and "ERR_HTTP_RESPONSE_CODE_FAILURE" in last_error:
                # A non-2xx HTTP status (e.g. HTTP 400 from LinkedIn's guest
                # search beyond its 1000-result ceiling) is terminal, not transient.
                return "", f"HTTPErrorPage: {last_error}"
            log.warning("LinkedIn guest navigation error on %s: %s", host, last_error)
            time.sleep(random.uniform(2.0, 4.0))
            continue
        _GUEST_LAST_REQUEST_TS = time.time()
        client.requests_made += 1
        status = resp.status if resp is not None else 0
        if fail_fast_on_http_error and status in (400, 404, 410):
            page.remove_listener("response", _on_document_response)
            return "", f"HTTPErrorPage: HTTP {status}"

        # LinkedIn's public 429 is a JavaScript challenge that sets a short-lived
        # `ccookie` cookie and reloads the requested URL. A real browser solves it
        # in a couple of seconds; wait for the reload response instead of treating
        # the initial 429 document as a final block. An empty-results page after
        # the challenge is also a valid final page (no job cards).
        html = ""
        resolved_by_reload = False
        if status == 429:
            deadline = time.time() + 14.0
            while time.time() < deadline:
                time.sleep(0.5)
                if any(s == 200 for s in nav_statuses):
                    resolved_by_reload = True
                    break
                try:
                    if page.locator(check_selector).count():
                        resolved_by_reload = True
                        break
                except Exception:  # noqa: BLE001
                    pass
            page.remove_listener("response", _on_document_response)
            if resolved_by_reload:
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=4000)
                except Exception:  # noqa: BLE001
                    pass
                if wait_selector:
                    try:
                        page.wait_for_selector(wait_selector, timeout=3500)
                    except Exception:  # noqa: BLE001
                        pass
        elif status == 200:
            page.remove_listener("response", _on_document_response)
            if wait_selector:
                try:
                    page.wait_for_selector(wait_selector, timeout=3500)
                except Exception:  # noqa: BLE001
                    pass
        else:
            page.remove_listener("response", _on_document_response)

        try:
            html = page.content()
        except Exception:  # noqa: BLE001
            html = ""
        final_url = ""
        try:
            final_url = (page.url or "").lower()
        except Exception:  # noqa: BLE001
            final_url = ""
        is_authwall = any(
            tok in final_url for tok in ("/authwall", "/checkpoint/", "/login", "/signup")
        )

        try:
            has_expected = bool(page.locator(check_selector).count())
        except Exception:  # noqa: BLE001
            has_expected = False

        if (
            (status == 200 or has_expected or resolved_by_reload)
            and not is_authwall
            and not _blocked_message(200 if (has_expected or resolved_by_reload) else status, html)
        ):
            # On page-1 search (`/jobs/search`), LinkedIn occasionally serves a 200
            # soft-block/login shell (or post-429 reload) with zero job cards.
            # Rotate host if there are no cards AND no genuine empty-results heading.
            if wait_selector == "div.base-search-card" and not has_expected:
                vis_head = BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)[:1500].lower()
                genuine_empty = any(
                    tok in vis_head
                    for tok in ("we couldn’t find", "we couldn't find", "no matching jobs", "did not match any jobs")
                )
                if not genuine_empty and attempt < max_attempts:
                    _GUEST_HOST_COOLDOWN_UNTIL[host] = time.time() + 60.0
                    client.host_cursor += 1
                    log.warning("LinkedIn guest returned 0 cards on %s; rotating host", host)
                    continue
            # Normal page (including a normal empty end-of-results page).
            _GUEST_CONSECUTIVE_429 = 0
            _GUEST_TOTAL_BLOCKS = 0
            _GUEST_BACKOFF_LEVEL = 0
            return html, ""

        blocked = _blocked_message(status if status != 200 else 429, html) or f"HTTP {status}"
        _GUEST_HOST_COOLDOWN_UNTIL[host] = time.time() + 120.0
        if status in (403, 999) and client.context is not None:
            try:
                client.context.clear_cookies()
            except Exception:  # noqa: BLE001
                pass
        client.host_cursor += 1
        _GUEST_CONSECUTIVE_429 += 1
        _GUEST_TOTAL_BLOCKS += 1
        last_error = blocked
        log.warning(
            "LinkedIn guest %s on %s after challenge wait (consecutive=%d, req #%d)",
            blocked,
            host,
            _GUEST_TOTAL_BLOCKS,
            client.requests_made,
        )
        if _GUEST_TOTAL_BLOCKS >= LINKEDIN_GUEST_MAX_CONSECUTIVE_429:
            return "", _mark_blocked(blocked)
        if _GUEST_CONSECUTIVE_429 >= 2:
            delay = min(
                LINKEDIN_GUEST_MAX_BACKOFF_SEC,
                LINKEDIN_GUEST_MIN_BACKOFF_SEC * (2 ** min(_GUEST_BACKOFF_LEVEL, 3)),
            ) + random.uniform(0.0, 5.0)
            _GUEST_BACKOFF_LEVEL += 1
            _GUEST_CONSECUTIVE_429 = 0
            log.warning("LinkedIn guest hard-block backoff %.0fs before next attempt", delay)
            time.sleep(delay)

    final_error = last_error or "LinkedIn guest request failed"
    if "blocked" in final_error.lower() or "429" in final_error:
        _mark_blocked(final_error)
    return "", final_error


# ---------------------------------------------------------------------------
# Block detection
# ---------------------------------------------------------------------------


def _blocked_message(status_code: int, text: str) -> str | None:
    if status_code in (401, 403, 429, 999):
        hint = ""
        if status_code == 429:
            hint = " — rate limited/challenged; use residential proxies (guest) or LinkedIn session cookies (voyager)"
        return f"Blocked HTTP {status_code}{hint}"
    low = (text or "")[:8000].lower()
    if any(marker in low for marker in _BLOCK_MARKERS):
        return "Blocked (authwall/challenge)"
    return None


# ---------------------------------------------------------------------------
# Guest transport parsers
# ---------------------------------------------------------------------------


def _guest_card_urn(card: Any) -> str:
    urn = card.get("data-entity-urn") if hasattr(card, "get") else ""
    if not urn:
        parent = card.find_parent("li") if hasattr(card, "find_parent") else None
        if parent is not None:
            urn = parent.get("data-entity-urn") or ""
    return str(urn or "")


def _parse_guest_search_cards(
    html: str,
    search_pool: str,
    role_track: str,
    *,
    hours_old: int | None = None,
    now_epoch: float | None = None,
) -> tuple[list[RawJob], int]:
    soup = BeautifulSoup(html or "", "html.parser")
    cards = soup.select("div.base-search-card")
    if not cards:
        cards = soup.select("div.base-card")
    cutoff_date: date | None = None
    if hours_old:
        cutoff_ts = (now_epoch if now_epoch is not None else time.time()) - hours_old * 3600
        cutoff_date = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).date()

    jobs: list[RawJob] = []
    seen_ids: set[str] = set()
    for card in cards:
        urn = _guest_card_urn(card)
        id_match = re.search(r"(\d+)\s*$", urn)
        raw_id = id_match.group(1) if id_match else ""
        title_tag = card.find("h3", class_="base-search-card__title")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""
        if not title:
            title_tag = card.find("h3")
            title = title_tag.get_text(" ", strip=True) if title_tag else ""
        if not raw_id or not title:
            continue
        if raw_id in seen_ids:
            continue

        company_tag = card.find("h4", class_="base-search-card__subtitle") or card.find("h4")
        company = company_tag.get_text(" ", strip=True) if company_tag else ""
        company_link = company_tag.find("a", href=True) if company_tag else None
        company_url = str(company_link["href"]).split("?")[0] if company_link else ""

        location_tag = card.find("span", class_="job-search-card__location") or card.find(
            "span", class_="job-search-card__location-new"
        )
        location = location_tag.get_text(" ", strip=True) if location_tag else "India"

        time_tag = card.find("time")
        if time_tag is None:
            parent_li = card.find_parent("li")
            if parent_li is not None:
                time_tag = parent_li.find("time")
        date_posted = str(time_tag.get("datetime") or "")[:10] if time_tag else ""
        if cutoff_date and date_posted:
            try:
                if date.fromisoformat(date_posted) < cutoff_date:
                    continue
            except ValueError:
                pass

        link_tag = card.find("a", class_="base-card__full-link") or card.find("a", href=re.compile(r"/jobs/view/"))
        job_url = str(link_tag.get("href") or "").split("?")[0] if link_tag else ""
        if not job_url.startswith("http"):
            job_url = f"{_BASE_URL}/jobs/view/{raw_id}"

        is_remote = "remote" in f"{title} {location}".lower()
        seen_ids.add(raw_id)
        jobs.append(
            RawJob(
                site="linkedin",
                board_job_id=f"linkedin:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted=date_posted,
                job_url=job_url,
                job_url_direct="",
                company_url=company_url,
                company_url_direct="",
                description="",
                salary_text="",
                experience_range="",
                skills=[],
                search_pool=search_pool,
                role_track=role_track,
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
            )
        )
    return jobs, len(cards)


def parse_guest_search_html(
    html: str,
    search_pool: str,
    role_track: str,
    *,
    hours_old: int | None = None,
    now_epoch: float | None = None,
) -> list[RawJob]:
    """Parse a LinkedIn guest `seeMoreJobPostings` HTML page into Stage-1 RawJobs."""
    jobs, _ = _parse_guest_search_cards(
        html, search_pool, role_track, hours_old=hours_old, now_epoch=now_epoch
    )
    return jobs


def _unpack_linkedin_redirect(url: str) -> str:
    """Extract target external URL from `<code id="applyUrl">` or `/redir/redirect?url=`."""
    candidate = (url or "").strip().strip('"').strip("'")
    if not candidate.startswith("http"):
        return ""
    parsed = urlparse(candidate)
    if "linkedin.com" in (parsed.netloc or "").lower() and "/redir/" in (parsed.path or ""):
        qs = parse_qs(parsed.query)
        target = (qs.get("url") or [""])[0]
        if target:
            candidate = unquote(target).strip()
            parsed = urlparse(candidate)
    host = (parsed.netloc or "").lower()
    if not candidate.startswith("http") or "linkedin.com" in host or "licdn.com" in host:
        return ""
    return candidate.split("?", 1)[0]


def parse_guest_detail_html(html: str) -> dict[str, Any]:
    """Extract description, date, experience and direct apply link from a guest job page."""
    soup = BeautifulSoup(html or "", "html.parser")
    out: dict[str, Any] = {
        "description": "",
        "date_posted": "",
        "experience_range": "",
        "salary_text": "",
        "job_url_direct": "",
        "company_url_direct": "",
    }

    for tag in soup.find_all("script", type="application/ld+json"):
        raw = tag.string or tag.get_text() or ""
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        entries = data if isinstance(data, list) else [data]
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("@type") != "JobPosting":
                continue
            out["description"] = _html_to_text(str(entry.get("description") or ""))
            out["date_posted"] = str(entry.get("datePosted") or "")[:10]
            exp_req = entry.get("experienceRequirements")
            if isinstance(exp_req, dict):
                months = exp_req.get("monthsOfExperience")
                if months:
                    yrs = round(float(months) / 12.0, 1)
                    out["experience_range"] = f"{int(yrs) if yrs.is_integer() else yrs}+ years"
            org = entry.get("hiringOrganization") or {}
            if isinstance(org, dict):
                same_as = org.get("sameAs") or org.get("url") or ""
                if isinstance(same_as, str) and same_as.startswith("http") and "linkedin.com" not in same_as:
                    out["company_url_direct"] = same_as
            break
        if out["description"]:
            break

    if not out["description"]:
        desc_el = soup.select_one(
            "div.show-more-less-html__markup, div.description__text, section.show-more-less-html"
        )
        if desc_el:
            out["description"] = _html_to_text(str(desc_el))

    salary_el = soup.select_one("div.compensation__salary, span.salary")
    if salary_el:
        out["salary_text"] = salary_el.get_text(" ", strip=True)

    # LinkedIn guest pages frequently embed external apply URLs inside `<code id="applyUrl"><!--"https://..."--></code>`.
    apply_code = soup.find("code", id="applyUrl")
    if apply_code:
        raw_code = apply_code.decode_contents() or apply_code.get_text() or ""
        m_url = re.search(r"https?://[^\s\"'<>]+", raw_code.replace("&amp;", "&"))
        if m_url:
            direct = _unpack_linkedin_redirect(m_url.group(0))
            if direct:
                out["job_url_direct"] = direct

    if not out["job_url_direct"]:
        for anchor in soup.find_all("a", href=True):
            href = str(anchor.get("href") or "")
            if not href.startswith("http"):
                continue
            classes = " ".join(anchor.get("class") or []).lower()
            tracking = str(anchor.get("data-tracking-control-name") or "").lower()
            if "apply" in classes or "apply" in tracking or "apply" in anchor.get_text(" ", strip=True).lower():
                direct = _unpack_linkedin_redirect(href)
                if direct:
                    out["job_url_direct"] = direct
                    break

    return out


# ---------------------------------------------------------------------------
# Voyager transport parsers
# ---------------------------------------------------------------------------


def build_voyager_search_query(keywords: str, location: str = "India", hours_old: int | None = None) -> str:
    """Build LinkedIn's Rest.li `query=(...)` blob (structure literal, values encoded)."""
    parts = ["origin:JOB_SEARCH_PAGE_KEYWORD_HISTORY", f"keywords:{quote(keywords, safe='')}"]
    if location:
        parts.append(f"locationUnion:(seoLocation:(location:{quote(location, safe='')}))")
    filters: list[str] = []
    if hours_old:
        filters.append(f"timePostedRange:List(r{int(hours_old) * 3600})")
    if filters:
        parts.append("selectedFilters:(" + ",".join(filters) + ")")
    parts.append("spellCorrectionEnabled:true")
    return "(" + ",".join(parts) + ")"


def build_voyager_search_url(keywords: str, location: str, start: int, count: int, hours_old: int | None) -> str:
    query = build_voyager_search_query(keywords, location, hours_old)
    return (
        f"{_VOYAGER_CARDS_URL}?decorationId={_VOYAGER_CARDS_DECORATION}"
        f"&count={count}&q=jobSearch&query={query}&start={start}"
    )


def _voyager_job_id(item: dict[str, Any], by_urn: dict[str, dict[str, Any]]) -> str:
    for key in ("jobPostingUrn", "jobPostingId", "entityUrn"):
        val = item.get(key)
        if val:
            digits = re.findall(r"(\d{6,})", str(val))
            if digits:
                return digits[-1]
    for ref_key in ("*jobPosting", "jobPosting"):
        ref = item.get(ref_key)
        if isinstance(ref, str) and ref in by_urn:
            digits = re.findall(r"(\d{6,})", ref)
            if digits:
                return digits[-1]
    return ""


def _voyager_text(val: Any) -> str:
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, dict):
        return str(val.get("text") or "").strip()
    return ""


def parse_voyager_search_payload(
    payload: dict[str, Any],
    search_pool: str,
    role_track: str,
    *,
    hours_old: int | None = None,
    now_epoch: float | None = None,
) -> list[RawJob]:
    """Parse `voyagerJobsDashJobCards` normalized JSON into Stage-1 RawJobs."""
    if not isinstance(payload, dict):
        return []
    # Real normalized responses wrap elements under `data`; older fixtures used top-level `elements`.
    root = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    elements = root.get("elements") if isinstance(root, dict) else None
    if not isinstance(elements, list):
        elements = payload.get("elements") if isinstance(payload.get("elements"), list) else []
    included = [it for it in (payload.get("included") or []) if isinstance(it, dict)]
    by_urn = {str(it.get("entityUrn")): it for it in included if it.get("entityUrn")}

    candidates: list[dict[str, Any]] = []
    for el in elements:
        if not isinstance(el, dict):
            continue
        union = el.get("jobCardUnion")
        if isinstance(union, dict):
            ref = union.get("*jobPostingCard") or union.get("jobPostingCard")
            if isinstance(ref, dict):
                candidates.append(ref)
            elif isinstance(ref, str) and ref in by_urn:
                candidates.append(by_urn[ref])
        elif el.get("jobPostingTitle") or el.get("jobPostingUrn"):
            candidates.append(el)
    if not candidates:
        # Fallback for fixtures/simple payloads without element references.
        for it in included:
            t = str(it.get("$type") or "")
            if t.endswith("JobPostingCard") and (it.get("jobPostingTitle") or it.get("title")):
                candidates.append(it)
            elif t.endswith("JobPosting") and it.get("title"):
                candidates.append(it)

    cutoff_date: date | None = None
    if hours_old:
        cutoff_ts = (now_epoch if now_epoch is not None else time.time()) - hours_old * 3600
        cutoff_date = datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).date()

    best: dict[str, tuple[int, dict[str, Any]]] = {}
    for card in candidates:
        raw_id = _voyager_job_id(card, by_urn)
        if not raw_id:
            continue
        title = str(card.get("jobPostingTitle") or "").strip()
        if not title:
            title = _voyager_text(card.get("title")) or str(card.get("title") or "").strip()
        company = _voyager_text(card.get("primaryDescription"))
        location_raw = _voyager_text(card.get("secondaryDescription"))
        listed: Any = card.get("listedAt")
        if not listed:
            for footer in card.get("footerItems") or []:
                if isinstance(footer, dict) and footer.get("type") == "LISTED_DATE" and footer.get("timeAt"):
                    listed = footer.get("timeAt")
                    break
        # Follow the linked JobPosting entity (if included) for missing fields.
        posting = None
        for ref_key in ("*jobPosting", "jobPosting"):
            ref = card.get(ref_key)
            if isinstance(ref, str) and ref in by_urn:
                posting = by_urn[ref]
                break
        if posting:
            title = title or str(posting.get("title") or "").strip()
            location_raw = location_raw or str(posting.get("formattedLocation") or "").strip()
            listed = listed or posting.get("listedAt")
        score = sum(bool(x) for x in (title, company, location_raw)) + int("JOBS_SEARCH" in str(card.get("entityUrn") or ""))
        prev = best.get(raw_id)
        if prev is None or score > prev[0]:
            best[raw_id] = (score, card)

    jobs: list[RawJob] = []
    for raw_id, (_, card) in best.items():
        title = (
            str(card.get("jobPostingTitle") or "").strip()
            or _voyager_text(card.get("title"))
        )
        posting = None
        for ref_key in ("*jobPosting", "jobPosting"):
            ref = card.get(ref_key)
            if isinstance(ref, str) and ref in by_urn:
                posting = by_urn[ref]
                break
        if posting and not title:
            title = str(posting.get("title") or "").strip()
        if not title:
            continue

        company = _voyager_text(card.get("primaryDescription"))
        location_raw = _voyager_text(card.get("secondaryDescription"))
        listed: Any = card.get("listedAt") or (posting.get("listedAt") if posting else None)
        if not listed:
            for footer in card.get("footerItems") or []:
                if isinstance(footer, dict) and footer.get("type") == "LISTED_DATE" and footer.get("timeAt"):
                    listed = footer.get("timeAt")
                    break

        date_posted = _epoch_to_date_str(listed)
        if cutoff_date and date_posted:
            try:
                if date.fromisoformat(date_posted) < cutoff_date:
                    continue
            except ValueError:
                pass

        work_marker = ""
        m = re.search(r"\(([^)]+)\)\s*$", location_raw)
        if m:
            work_marker = m.group(1).strip()
            location_raw = location_raw[: m.start()].strip()
        location = location_raw or "India"
        workplace = " ".join(str(x) for x in (card.get("workplaceTypes") or []))
        if posting and not workplace:
            workplace = " ".join(str(x) for x in (posting.get("workplaceTypes") or []))
        is_remote = (
            "remote" in work_marker.lower()
            or "fs_workplaceType:2" in workplace
            or "remote" in f"{title} {location}".lower()
        )

        salary_text = _voyager_text(card.get("tertiaryDescription"))
        if not _looks_like_salary(salary_text):
            salary_text = ""

        job_url = f"{_BASE_URL}/jobs/view/{raw_id}"
        jobs.append(
            RawJob(
                site="linkedin",
                board_job_id=f"linkedin:{raw_id}",
                title=title,
                company=company,
                location=location,
                is_remote=is_remote,
                date_posted=date_posted,
                job_url=job_url,
                job_url_direct="",
                company_url="",
                company_url_direct="",
                description="",
                salary_text=salary_text,
                experience_range="",
                skills=[],
                search_pool=search_pool,
                role_track=role_track,
                dedupe_key=build_dedupe_key(title, company, location, is_remote),
            )
        )
    return jobs


def _find_union_url(obj: Any, keys: tuple[str, ...]) -> str:
    if isinstance(obj, dict):
        for key in keys:
            val = obj.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val
        for val in obj.values():
            found = _find_union_url(val, keys)
            if found:
                return found
    elif isinstance(obj, list):
        for val in obj:
            found = _find_union_url(val, keys)
            if found:
                return found
    return ""


def parse_voyager_detail_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse `jobs/jobPostings/{id}` normalized JSON into a detail dict."""
    out: dict[str, Any] = {
        "description": "",
        "date_posted": "",
        "experience_range": "",
        "salary_text": "",
        "job_url_direct": "",
        "company": "",
        "company_url": "",
        "company_url_direct": "",
        "is_remote": False,
        "title": "",
        "location": "",
    }
    if not isinstance(payload, dict):
        return out
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    included = [it for it in (payload.get("included") or []) if isinstance(it, dict)]

    out["title"] = str(data.get("title") or "").strip()
    desc = data.get("description")
    if isinstance(desc, dict):
        out["description"] = _html_to_text(str(desc.get("text") or ""))
    elif isinstance(desc, str):
        out["description"] = _html_to_text(desc)
    out["date_posted"] = _epoch_to_date_str(data.get("listedAt"))
    out["location"] = str(data.get("formattedLocation") or "").strip()

    workplace = data.get("workplaceTypes") or []
    if data.get("workRemoteAllowed") is True or any(
        str(w).endswith(":2") or "remote" in str(w).lower() for w in workplace
    ):
        out["is_remote"] = True

    salary = data.get("salaryInsights")
    if isinstance(salary, dict) and salary.get("insightExists") is not False:
        out["salary_text"] = str(salary.get("salaryText") or "").strip()
    elif isinstance(salary, str) and _looks_like_salary(salary):
        out["salary_text"] = salary.strip()

    out["job_url_direct"] = _find_union_url(data.get("applyMethod"), ("companyApplyUrl", "easyApplyUrl"))

    company_entity: dict[str, Any] | None = None
    company_details = data.get("companyDetails")
    if isinstance(company_details, dict):
        comp_urn = company_details.get("company")
        resolution = company_details.get("companyResolutionResult") or company_details.get(
            "*companyResolutionResult"
        )
        if isinstance(resolution, dict):
            company_entity = resolution
        elif isinstance(comp_urn, str):
            for inc in included:
                if inc.get("entityUrn") == comp_urn:
                    company_entity = inc
                    break
            if company_entity is None and comp_urn.startswith("urn:li:fsd_company:"):
                # Older decorations inline company data as `companyDetails` -> `companyResolutionResult`.
                company_entity = company_details
    if company_entity:
        out["company"] = str(company_entity.get("name") or "").strip()
        universal = str(company_entity.get("universalName") or "").strip()
        if universal:
            out["company_url"] = f"{_BASE_URL}/company/{universal}"
        website = str(company_entity.get("url") or company_entity.get("companyPageUrl") or "").strip()
        if website.startswith("http") and "linkedin.com" not in website:
            out["company_url_direct"] = website

    return out


# ---------------------------------------------------------------------------
# Stage-1 cell scrapers
# ---------------------------------------------------------------------------


def _guest_search_params(cell: dict[str, Any], config: RunConfig, *, start: int | None = None) -> dict[str, str]:
    params: dict[str, str] = {
        "keywords": str(cell["search_term"]),
        "location": str(cell.get("location") or "India"),
        "sortBy": "DD",
        "distance": "25",
    }
    if config.hours_old:
        params["f_TPR"] = f"r{int(config.hours_old) * 3600}"
    if cell.get("linkedin_remote_only") or cell.get("is_remote"):
        params["f_WT"] = "2"
    if start is not None:
        params["start"] = str(start)
    return params


def _raw_guest_card_ids(html: str) -> list[str]:
    soup = BeautifulSoup(html or "", "html.parser")
    cards = soup.select("div.base-search-card") or soup.select("div.base-card")
    ids: list[str] = []
    for card in cards:
        urn = _guest_card_urn(card)
        m = re.search(r"(\d+)\s*$", urn)
        if m:
            ids.append(m.group(1))
    return ids


def _scrape_cell_guest(client: LinkedInClient, cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    """Scrape a LinkedIn public search cell with NO result cap.

    Page 1 comes from the server-rendered public search page (up to 60 cards).
    When LinkedIn shows the "See more jobs" control, additional pages come from
    the public logged-out guest API in 10-card pages until LinkedIn returns an
    empty/end page or a page older than the requested window. All requests go
    through the clean logged-out browser with host rotation and 429 backoff.
    """
    raw_wanted = cell.get("results_wanted")
    wanted = int(raw_wanted) if raw_wanted is not None else None
    collected: list[RawJob] = []
    errors: dict[str, str] = {}
    seen_ids: set[str] = set()

    def add_batch(batch: list[RawJob]) -> int:
        added = 0
        for job in batch:
            if job.board_job_id in seen_ids:
                continue
            seen_ids.add(job.board_job_id)
            collected.append(job)
            added += 1
        return added

    base_params = _guest_search_params(cell, config)
    path = _GUEST_SEARCH_PATH + "?" + urlencode(base_params)
    html, err = _navigate_guest_page(client, path, wait_selector="div.base-search-card")
    if err:
        errors["linkedin"] = err
        return collected, errors
    batch, card_count = _parse_guest_search_cards(
        html, cell["search_pool"], cell["role_track"], hours_old=config.hours_old
    )
    add_batch(batch)
    first_page_count = card_count
    has_more = "infinite-scroller__show-more-button" in (html or "") or "See more jobs" in (html or "")
    log.info(
        "LinkedIn guest %s: page 1 -> %d cards (%d kept, seeMore=%s)",
        cell["search_pool"],
        first_page_count,
        len(collected),
        has_more,
    )
    if not has_more or first_page_count == 0:
        return collected, errors
    if wanted is not None and len(collected) >= wanted:
        return collected[:wanted], errors

    # Guest API pagination. `start` is the offset into the filtered result set.
    start = first_page_count
    page = 1
    duplicate_pages = 0
    while True:
        if wanted is not None and len(collected) >= wanted:
            break
        if start >= LINKEDIN_GUEST_RESULT_CEILING:
            log.warning(
                "LinkedIn guest %s: reached LinkedIn's public %d-result ceiling (collected %d)",
                cell["search_pool"],
                LINKEDIN_GUEST_RESULT_CEILING,
                len(collected),
            )
            break
        api_params = _guest_search_params(cell, config, start=start)
        api_path = _GUEST_SEARCH_API_PATH + "?" + urlencode(api_params)
        html, err = _navigate_guest_page(client, api_path, fail_fast_on_http_error=True)
        if err:
            if err.startswith("HTTPErrorPage"):
                log.info(
                    "LinkedIn guest %s: LinkedIn returned an HTTP error at start=%d; treating as end of results",
                    cell["search_pool"],
                    start,
                )
            else:
                errors["linkedin"] = err
            break
        soup = BeautifulSoup(html or "", "html.parser")
        cards = soup.select("div.base-search-card") or soup.select("div.base-card")
        raw_ids = _raw_guest_card_ids(html)
        if not cards or not raw_ids:
            log.info("LinkedIn guest %s: end of results at start=%d (page %d)", cell["search_pool"], start, page)
            break
        new_raw_ids = [cid for cid in raw_ids if f"linkedin:{cid}" not in seen_ids]
        batch, _ = _parse_guest_search_cards(
            html, cell["search_pool"], cell["role_track"], hours_old=config.hours_old
        )
        added = add_batch(batch)
        log.info(
            "LinkedIn guest %s: page %d start=%d -> %d cards (%d new raw, %d kept total)",
            cell["search_pool"],
            page + 1,
            start,
            len(raw_ids),
            len(new_raw_ids),
            len(collected),
        )
        if not new_raw_ids:
            duplicate_pages += 1
            if duplicate_pages >= 3:
                log.warning(
                    "LinkedIn guest %s: guest API returned only duplicates at start=%d; stopping pagination",
                    cell["search_pool"],
                    start,
                )
                break
        else:
            duplicate_pages = 0
        start += len(raw_ids)
        page += 1
        if len(raw_ids) < 10:
            break
        if added == 0 and len(batch) == 0 and len(raw_ids) >= 10:
            # All cards on this page were outside the window. If pages are
            # sorted newest-first, subsequent pages are older too.
            break

    return collected[:wanted] if wanted is not None else collected, errors


def _scrape_cell_voyager(client: LinkedInClient, cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    raw_wanted = cell.get("results_wanted")
    wanted = int(raw_wanted) if raw_wanted is not None else None
    term = str(cell["search_term"])
    location = str(cell.get("location") or "India")
    collected: list[RawJob] = []
    errors: dict[str, str] = {}
    seen_ids: set[str] = set()
    start = 0
    page = 0
    count = LINKEDIN_VOYAGER_PAGE_SIZE

    while (wanted is None or len(collected) < wanted):
        if page > 0:
            time.sleep(random.uniform(*LINKEDIN_SEARCH_JITTER_SEC))
        url = build_voyager_search_url(term, location, start, count, config.hours_old)
        try:
            resp = client.session.get(url, timeout=25)
        except Exception as exc:  # noqa: BLE001
            errors["linkedin"] = f"{type(exc).__name__}: {exc}"
            break
        blocked = _blocked_message(resp.status_code, resp.text[:1000])
        if blocked:
            errors["linkedin"] = _mark_blocked(blocked)
            break
        if resp.status_code != 200:
            errors["linkedin"] = f"HTTP {resp.status_code}"
            break
        try:
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            errors["linkedin"] = f"JSONError: {exc}"
            break

        batch = parse_voyager_search_payload(
            payload,
            cell["search_pool"],
            cell["role_track"],
            hours_old=config.hours_old,
        )
        root = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
        elements = root.get("elements") if isinstance(root, dict) else None
        paging = root.get("paging") if isinstance(root, dict) else None
        raw_count = len(elements) if isinstance(elements, list) else 0
        if raw_count == 0 and not batch:
            break
        for job in batch:
            if job.board_job_id in seen_ids:
                continue
            seen_ids.add(job.board_job_id)
            collected.append(job)
        step = max(raw_count, len(batch))
        start += step
        total = paging.get("total") if isinstance(paging, dict) else None
        if step < count or (isinstance(total, int) and start >= total):
            break
        page += 1

    return collected[:wanted] if wanted is not None else collected, errors


def scrape_linkedin_cell(cell: dict[str, Any], config: RunConfig) -> tuple[list[RawJob], dict[str, str]]:
    """Run one Stage-1 scrape cell for LinkedIn (public guest browser or explicit Voyager)."""
    if _LINKEDIN_BLOCKED is not None:
        return [], {"linkedin": _LINKEDIN_BLOCKED}
    client = open_linkedin_client(config)
    if client.transport == "voyager":
        return _scrape_cell_voyager(client, cell, config)
    return _scrape_cell_guest(client, cell, config)


# ---------------------------------------------------------------------------
# Stage-2 detail hydration
# ---------------------------------------------------------------------------


def _fetch_single_detail(client: LinkedInClient, job: RawJob, config: RunConfig) -> bool:
    raw_id = job.board_job_id.split(":", 1)[1] if ":" in job.board_job_id else ""
    if not raw_id:
        return False

    if client.transport == "voyager":
        url = f"{_VOYAGER_DETAIL_URL.format(job_id=raw_id)}?decorationId={_VOYAGER_DETAIL_DECORATION}"
        try:
            resp = client.session.get(url, timeout=25)
        except Exception as exc:  # noqa: BLE001
            log.warning("LinkedIn Voyager detail %s failed: %s", raw_id, type(exc).__name__)
            return False
        blocked = _blocked_message(resp.status_code, resp.text[:1000])
        if blocked:
            _mark_blocked(blocked)
            return False
        if resp.status_code != 200:
            log.warning("LinkedIn Voyager detail %s -> HTTP %s", raw_id, resp.status_code)
            return False
        try:
            detail = parse_voyager_detail_payload(resp.json())
        except Exception as exc:  # noqa: BLE001
            log.warning("LinkedIn Voyager detail %s JSON error: %s", raw_id, type(exc).__name__)
            return False
    else:
        # Logged-out `/jobs/view/<id>` redirects to the authwall; the public guest
        # job-posting fragment serves the full description without an account.
        path = _GUEST_DETAIL_API_PATH.format(job_id=raw_id)
        html, err = _navigate_guest_page(
            client,
            path,
            wait_selector="div.show-more-less-html__markup, div.description__text",
            pacing_range=LINKEDIN_DETAIL_JITTER_SEC,
        )
        if err:
            log.warning("LinkedIn guest detail %s failed: %s", raw_id, err)
            return False
        detail = parse_guest_detail_html(html)

    if not detail:
        return False
    if detail.get("description"):
        job.description = str(detail["description"])
    if detail.get("date_posted") and not job.date_posted:
        job.date_posted = str(detail["date_posted"])
    if detail.get("experience_range") and not job.experience_range:
        job.experience_range = str(detail["experience_range"])
    if detail.get("salary_text") and not job.salary_text:
        job.salary_text = str(detail["salary_text"])
    if detail.get("job_url_direct") and not job.job_url_direct:
        job.job_url_direct = str(detail["job_url_direct"])
    if detail.get("company_url") and not job.company_url:
        job.company_url = str(detail["company_url"])
    if detail.get("company_url_direct") and not job.company_url_direct:
        job.company_url_direct = str(detail["company_url_direct"])
    if detail.get("is_remote"):
        job.is_remote = True
    return bool(job.description or detail.get("job_url_direct") or detail.get("date_posted"))


def open_linkedin_client(config: RunConfig) -> LinkedInClient:
    """Public factory used by Stage-1 cells and the Stage-2 detail loop.

    Caches the client per transport for the duration of the run so guest browser
    state and Voyager CSRF sessions are reused instead of re-bootstrapped per cell.
    """
    global _SHARED_LINKEDIN_CLIENT
    transport, _ = resolve_linkedin_transport(config)
    if _SHARED_LINKEDIN_CLIENT is not None and _SHARED_LINKEDIN_CLIENT.transport == transport:
        return _SHARED_LINKEDIN_CLIENT
    close_linkedin_clients()
    _SHARED_LINKEDIN_CLIENT = _build_client(config)
    return _SHARED_LINKEDIN_CLIENT


def linkedin_detail_delay() -> float:
    return random.uniform(*LINKEDIN_DETAIL_JITTER_SEC)


def fetch_linkedin_detail(client: LinkedInClient, job: RawJob, config: RunConfig) -> bool:
    """Hydrate one LinkedIn survivor in place; returns True on a useful fetch."""
    return _fetch_single_detail(client, job, config)
