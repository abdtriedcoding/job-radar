"""Self-expanding boutique software agency & studio discovery engine.

Targets two high-signal pools:
- ``tier1_direct_intl``: Boutique software/IT agencies in US / UK / EU / AU / CA / SG / UAE
  building with React / Next.js / Node.js / NestJS / TypeScript / AI.
- ``tier2_bridge_india``: Indian product engineering studios explicitly serving US / UK / EU startups.

Uses polite, read-only public HTML search (no CAPTCHA bypass) and concurrent ATS board
mining via :func:`job_radar.agency_seeder._detect_ats_from_links`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

from job_radar.agency_seeder import _detect_ats_from_links
from job_radar.config import DATA_DIR
from job_radar.enrichment import IGNORED_DOMAINS, _clean_domain, _default_session
from job_radar.storage import JobStore, utc_now_iso

log = logging.getLogger(__name__)

DDG_HTML_URL = "https://html.duckduckgo.com/html/"
DISCOVERED_ATS_PATH = DATA_DIR / "discovered_ats_boards.json"

TIER_1_DIRECT_INTL = "tier1_direct_intl"
TIER_2_BRIDGE_INDIA = "tier2_bridge_india"

DEFAULT_DISCOVERY_QUERIES: tuple[str, ...] = (
    '"Vercel partner" agency Next.js TypeScript',
    '"Sanity partner" agency React Next.js',
    '"Supabase partner" agency Next.js Node.js',
    'boutique "Next.js agency" US UK EU remote',
    '"NestJS consultancy" OR "NestJS agency" TypeScript Node.js',
    'India software studio "US UK startups" React Next.js Node.js',
    'India product engineering studio "US startups" AI TypeScript',
)

NOISE_DOMAINS: frozenset[str] = frozenset(
    {
        # Review / directory / marketplace aggregators
        "clutch.co",
        "goodfirms.co",
        "designrush.com",
        "sortlist.com",
        "topdevelopers.co",
        "themanifest.com",
        "itfirms.co",
        "selectedfirms.co",
        "techreviewer.co",
        "extract.co",
        "agencyvista.com",
        "semrush.com",
        "g2.com",
        "capterra.com",
        "trustpilot.com",
        "softwareworld.co",
        "toptal.com",
        "upwork.com",
        "fiverr.com",
        "freelancer.com",
        "peopleperhour.com",
        "guru.com",
        "crunchbase.com",
        "producthunt.com",
        "wellfound.com",
        "angel.co",
        "ycombinator.com",
        "workatastartup.com",
        "glassdoor.com",
        "glassdoor.co.in",
        "indeed.com",
        "in.indeed.com",
        "naukri.com",
        "ambitionbox.com",
        "ziprecruiter.com",
        "monster.com",
        "dice.com",
        # Social / content / developer community platforms
        "linkedin.com",
        "lnkd.in",
        "github.com",
        "github.io",
        "gitlab.com",
        "bitbucket.org",
        "youtube.com",
        "youtu.be",
        "medium.com",
        "dev.to",
        "hashnode.com",
        "hashnode.dev",
        "substack.com",
        "reddit.com",
        "quora.com",
        "wikipedia.org",
        "wikimedia.org",
        "stackoverflow.com",
        "stackexchange.com",
        "x.com",
        "twitter.com",
        "facebook.com",
        "instagram.com",
        "pinterest.com",
        "tiktok.com",
        "behance.net",
        "dribbble.com",
        "figma.com",
        "loom.com",
        "vimeo.com",
        # Vendor / platform / framework homepages
        "vercel.com",
        "vercel.app",
        "sanity.io",
        "supabase.com",
        "supabase.io",
        "nextjs.org",
        "nestjs.com",
        "reactjs.org",
        "react.dev",
        "nodejs.org",
        "typescriptlang.org",
        "npmjs.com",
        "netlify.com",
        "netlify.app",
        "heroku.com",
        "herokuapp.com",
        "railway.app",
        "render.com",
        "cloudflare.com",
        "amazon.com",
        "aws.amazon.com",
        "google.com",
        "cloud.google.com",
        "microsoft.com",
        "azure.microsoft.com",
        "apple.com",
        "shopify.com",
        "webflow.com",
        "webflow.io",
        "wix.com",
        "wordpress.com",
        "wordpress.org",
        "squarespace.com",
        "notion.so",
        "notion.site",
        # Search engines & major press
        "duckduckgo.com",
        "bing.com",
        "yahoo.com",
        "forbes.com",
        "bloomberg.com",
        "techcrunch.com",
        "wired.com",
        "medium.com",
        "zdnet.com",
        "infoq.com",
        "smashingmagazine.com",
        "freecodecamp.org",
        "geeksforgeeks.org",
        "tutorialspoint.com",
        "w3schools.com",
    }
    | IGNORED_DOMAINS
)

_BLOCK_MARKERS = (
    "anomaly-modal",
    "verify you are human",
    "captcha",
    "unusual traffic",
    "bots use duckduckgo",
    "robot check",
)

_INDIA_MARKERS = (
    "india",
    "indian",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "pune",
    "mumbai",
    "delhi",
    "new delhi",
    "noida",
    "gurugram",
    "gurgaon",
    "chennai",
    "ahmedabad",
    "kochi",
    "jaipur",
    "kolkata",
    "indore",
)

_INTL_CLIENT_MARKERS = (
    "us ",
    "usa",
    "u.s.",
    "uk ",
    "u.k.",
    "eu ",
    "europe",
    "european",
    "north america",
    "global startups",
    "international",
    "us/uk",
    "us/uk/eu",
)

_TLD_COUNTRY_MAP: tuple[tuple[str, str, str], ...] = (
    (".co.uk", "UK", "GBP"),
    (".uk", "UK", "GBP"),
    (".co.in", "India", "USD"),
    (".in", "India", "USD"),
    (".de", "Germany", "EUR"),
    (".nl", "Netherlands", "EUR"),
    (".fr", "France", "EUR"),
    (".eu", "EU", "EUR"),
    (".com.au", "Australia", "AUD"),
    (".au", "Australia", "AUD"),
    (".ca", "Canada", "CAD"),
    (".sg", "Singapore", "SGD"),
    (".ae", "UAE", "AED"),
)

_STACK_PATTERNS: tuple[tuple[str, str], ...] = (
    ("next.js", r"\bnext\.?js\b"),
    ("react", r"\breact(?:\.?js)?\b"),
    ("node.js", r"\bnode\.?js\b"),
    ("nestjs", r"\bnest\.?js\b|\bnestjs\b"),
    ("typescript", r"\btypescript\b"),
    ("ai", r"\b(?:ai|llm|genai|generative ai|openai|langchain)\b"),
    ("vercel", r"\bvercel\b"),
    ("sanity", r"\bsanity\b"),
    ("supabase", r"\bsupabase\b"),
    ("graphql", r"\bgraphql\b"),
    ("postgres", r"\bpostgres(?:ql)?\b"),
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_TITLE_SPLIT_RE = re.compile(r"\s+(?:\||—|–|-|:|•)\s+")


def _slugify(name: str) -> str:
    return _SLUG_RE.sub("-", (name or "").lower()).strip("-")


def _is_noise_domain(domain: str) -> bool:
    """Return True if domain (or any parent domain) is in the noise/aggregator blocklist."""
    d = _clean_domain(domain)
    if not d or "." not in d:
        return True
    for blocked in NOISE_DOMAINS:
        if d == blocked or d.endswith("." + blocked):
            return True
    return False


def _unwrap_search_url(raw_href: str) -> str:
    """Decode DuckDuckGo HTML redirect URLs (``//duckduckgo.com/l/?uddg=...``) into target URLs."""
    href = (raw_href or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    host = (parsed.netloc or "").lower()
    if "duckduckgo.com" in host and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        target = qs.get("uddg", [""])[0]
        return unquote(target).strip() if target else ""
    if parsed.scheme in ("http", "https"):
        return href
    return ""


def _infer_country_currency(domain: str, text: str) -> tuple[str, str]:
    low_domain = (domain or "").lower()
    for suffix, country, currency in _TLD_COUNTRY_MAP:
        if low_domain.endswith(suffix):
            return country, currency

    low = (text or "").lower()
    if any(m in low for m in _INDIA_MARKERS):
        return "India", "USD"
    if re.search(r"\b(uk|united kingdom|london|manchester|bristol)\b", low):
        return "UK", "GBP"
    if re.search(r"\b(uae|dubai|abu dhabi)\b", low):
        return "UAE", "AED"
    if re.search(r"\b(singapore)\b", low):
        return "Singapore", "SGD"
    if re.search(r"\b(australia|sydney|melbourne|brisbane)\b", low):
        return "Australia", "AUD"
    if re.search(r"\b(canada|toronto|vancouver|montreal)\b", low):
        return "Canada", "CAD"
    if re.search(r"\b(germany|berlin|munich|netherlands|amsterdam|eu|europe|france|paris|ireland|dublin)\b", low):
        return "EU", "EUR"
    if re.search(r"\b(usa|united states|new york|san francisco|austin|seattle|us startups?)\b", low):
        return "US", "USD"
    return "Global", "USD"


def _extract_stack_tags(*texts: str) -> list[str]:
    blob = " ".join(t or "" for t in texts).lower()
    found: list[str] = []
    for tag, pattern in _STACK_PATTERNS:
        if re.search(pattern, blob):
            found.append(tag)
    return found


def _clean_agency_name(title: str, domain: str) -> str:
    raw = (title or "").strip()
    if raw:
        parts = _TITLE_SPLIT_RE.split(raw)
        candidate = parts[0].strip()
        if 2 <= len(candidate) <= 60:
            return candidate
    stem = (domain or "").split(".", 1)[0].replace("-", " ").replace("_", " ").strip()
    return stem.title() or domain


def classify_agency_tier(country: str, why_fit: str) -> str:
    """Classify an agency as ``tier1_direct_intl`` or ``tier2_bridge_india``."""
    country_low = (country or "").strip().lower()
    fit_low = (why_fit or "").strip().lower()

    country_is_india = country_low in {"india", "in"} or any(
        m in country_low for m in _INDIA_MARKERS
    )
    if country_is_india:
        return TIER_2_BRIDGE_INDIA

    # Detect Indian bridge studio from fit summary even if country wasn't populated.
    fit_has_india = any(m in fit_low for m in _INDIA_MARKERS)
    fit_has_intl = any(m in fit_low for m in _INTL_CLIENT_MARKERS)
    if fit_has_india and fit_has_intl:
        return TIER_2_BRIDGE_INDIA

    return TIER_1_DIRECT_INTL


def _looks_blocked(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    low = (body or "").lower()
    return any(marker in low for marker in _BLOCK_MARKERS)


def discover_agencies_from_web(
    queries: Iterable[str] | None = None,
    max_per_query: int = 12,
    timeout: float = 6.0,
    *,
    delay: float = 1.2,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Query DuckDuckGo HTML search for boutique agencies and partner studios.

    Gracefully skips any query that errors, times out, or returns a bot/block page.
    Never attempts CAPTCHA bypass.
    """
    query_list = list(queries) if queries is not None else list(DEFAULT_DISCOVERY_QUERIES)
    owns_session = session is None
    sess = session or _default_session()
    seen_domains: set[str] = set()
    candidates: list[dict[str, Any]] = []

    try:
        for idx, query in enumerate(query_list):
            q = (query or "").strip()
            if not q:
                continue
            if idx > 0 and delay > 0:
                time.sleep(delay)

            try:
                resp = sess.get(
                    DDG_HTML_URL,
                    params={"q": q},
                    timeout=timeout,
                    allow_redirects=True,
                )
            except requests.RequestException as exc:
                log.warning("Agency discovery query failed (%s): %s", q, exc)
                continue

            if resp.status_code != 200 or _looks_blocked(resp.status_code, resp.text):
                log.warning(
                    "Agency discovery query skipped (status=%s, possible block): %s",
                    resp.status_code,
                    q,
                )
                continue

            soup = BeautifulSoup(resp.text or "", "html.parser")
            query_count = 0
            for result in soup.select(".result, .web-result"):
                if query_count >= max_per_query:
                    break
                link_el = result.select_one("a.result__a, a[href]")
                if not link_el:
                    continue
                target_url = _unwrap_search_url(str(link_el.get("href") or ""))
                if not target_url:
                    continue
                parsed = urlparse(target_url)
                domain = _clean_domain(parsed.netloc)
                if not domain or domain in seen_domains or _is_noise_domain(domain):
                    continue

                title = link_el.get_text(" ", strip=True)
                snippet_el = result.select_one(".result__snippet")
                snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
                website = f"{parsed.scheme or 'https'}://{parsed.netloc.lower()}"

                country, currency = _infer_country_currency(domain, f"{q} {title} {snippet}")
                stack_tags = _extract_stack_tags(q, title, snippet)
                why_fit = snippet[:280].strip() if snippet else f"Discovered via query: {q}"
                tier = classify_agency_tier(country, f"{q} {why_fit}")
                name = _clean_agency_name(title, domain)

                seen_domains.add(domain)
                candidates.append(
                    {
                        "name": name,
                        "slug": _slugify(name) or _slugify(domain),
                        "website": website,
                        "domain": domain,
                        "country": country,
                        "city": "",
                        "region_currency": currency,
                        "stack_tags": stack_tags,
                        "careers_url": "",
                        "ats_hint": "",
                        "ats_slug": "",
                        "why_good_fit": why_fit,
                        "source_url": target_url,
                        "tier": tier,
                    }
                )
                query_count += 1
    finally:
        if owns_session:
            sess.close()

    return candidates


def _load_discovered_boards(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict)]
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Could not read %s: %s", path, exc)
    return []


def _merge_discovered_boards(path: Path, new_boards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    existing = _load_discovered_boards(path)
    seen: set[tuple[str, str]] = {
        (str(b.get("ats") or "").lower(), str(b.get("slug") or "").lower())
        for b in existing
        if b.get("ats") and b.get("slug")
    }
    merged = list(existing)
    for board in new_boards:
        key = (str(board.get("ats") or "").lower(), str(board.get("slug") or "").lower())
        if not key[0] or not key[1] or key in seen:
            continue
        seen.add(key)
        merged.append(board)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return merged


def _mine_one_agency_ats(
    agency: dict[str, Any],
    timeout: float,
    session_factory: Callable[[], requests.Session],
) -> tuple[int, dict[str, Any]] | None:
    urls_to_try: list[str] = []
    careers_url = str(agency.get("careers_url") or "").strip()
    website = str(agency.get("website") or "").strip()
    if careers_url:
        urls_to_try.append(careers_url)
    if website:
        base = website.rstrip("/")
        if base not in urls_to_try:
            urls_to_try.append(f"{base}/careers")
        if base not in urls_to_try:
            urls_to_try.append(base)

    if not urls_to_try:
        return None

    sess = session_factory()
    try:
        for url in urls_to_try:
            try:
                resp = sess.get(url, timeout=timeout, allow_redirects=True)
            except requests.RequestException:
                continue
            if resp.status_code != 200 or not resp.text:
                continue
            ats_hint, ats_slug, found_url = _detect_ats_from_links(resp.text)
            if ats_hint and ats_slug:
                return (
                    int(agency["id"]),
                    {
                        "name": str(agency.get("name") or ""),
                        "ats": ats_hint,
                        "slug": ats_slug,
                        "url": found_url,
                        "careers_url": careers_url or url,
                        "country": str(agency.get("country") or ""),
                        "tier": classify_agency_tier(
                            str(agency.get("country") or ""),
                            str(agency.get("why_good_fit") or ""),
                        ),
                        "discovered_at": utc_now_iso(),
                    },
                )
    finally:
        sess.close()
    return None


def auto_mine_agency_ats(
    store: JobStore,
    agencies_limit: int = 25,
    timeout: float = 5.0,
    max_workers: int = 6,
    *,
    boards_path: Path | None = None,
    session_factory: Callable[[], requests.Session] | None = None,
) -> list[dict[str, Any]]:
    """Scan careers pages of agencies missing ATS metadata and persist newly found boards."""
    rows = store.conn.execute(
        """
        SELECT id, name, website, careers_url, country, why_good_fit
        FROM agencies
        WHERE (ats_hint = '' OR ats_hint IS NULL OR ats_slug = '' OR ats_slug IS NULL)
          AND (careers_url != '' OR website != '')
        ORDER BY id ASC
        LIMIT ?
        """,
        (max(1, int(agencies_limit)),),
    ).fetchall()
    targets = [dict(r) for r in rows]
    if not targets:
        return []

    factory = session_factory or _default_session
    found_boards: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool:
        futs = [pool.submit(_mine_one_agency_ats, agency, timeout, factory) for agency in targets]
        for fut in as_completed(futs):
            result = fut.result()
            if not result:
                continue
            agency_id, board = result
            store.update_agency(
                agency_id,
                ats_hint=board["ats"],
                ats_slug=board["slug"],
                careers_url=board["careers_url"],
                verified_at=board["discovered_at"],
            )
            found_boards.append(board)

    if found_boards:
        _merge_discovered_boards(boards_path or DISCOVERED_ATS_PATH, found_boards)
    return found_boards


def run_agency_discovery(
    store: JobStore,
    max_new: int = 30,
    mine_ats: bool = True,
    *,
    queries: Iterable[str] | None = None,
    max_per_query: int = 12,
    timeout: float = 6.0,
    delay: float = 1.2,
    boards_path: Path | None = None,
    session: requests.Session | None = None,
    session_factory: Callable[[], requests.Session] | None = None,
) -> dict[str, Any]:
    """Run full agency discovery: web search -> dedupe & insert -> optional ATS mining."""
    existing_rows = store.conn.execute("SELECT domain, slug FROM agencies").fetchall()
    existing_domains = {_clean_domain(str(r["domain"] or "")) for r in existing_rows if r["domain"]}
    existing_slugs = {str(r["slug"] or "").strip().lower() for r in existing_rows if r["slug"]}

    candidates = discover_agencies_from_web(
        queries=queries,
        max_per_query=max_per_query,
        timeout=timeout,
        delay=delay,
        session=session,
    )

    inserted = 0
    skipped_dupe = 0
    new_agencies: list[dict[str, Any]] = []

    for cand in candidates:
        domain = _clean_domain(str(cand.get("domain") or ""))
        slug = str(cand.get("slug") or _slugify(str(cand.get("name") or ""))).lower()
        if (domain and domain in existing_domains) or (slug and slug in existing_slugs):
            skipped_dupe += 1
            continue
        if inserted >= max_new:
            continue

        record = dict(cand)
        record["domain"] = domain
        record["slug"] = slug
        # Preserve tier classification in notes so existing schema requires no migration.
        tier = classify_agency_tier(
            str(record.get("country") or ""),
            str(record.get("why_good_fit") or ""),
        )
        record["tier"] = tier
        agency_id = store.upsert_agency(record)
        store.update_agency(agency_id, notes=f"tier:{tier}")

        record["id"] = agency_id
        new_agencies.append(record)
        existing_domains.add(domain)
        existing_slugs.add(slug)
        inserted += 1

    ats_boards: list[dict[str, Any]] = []
    if mine_ats:
        ats_boards = auto_mine_agency_ats(
            store,
            timeout=timeout,
            boards_path=boards_path,
            session_factory=session_factory,
        )

    return {
        "candidates_found": len(candidates),
        "inserted": inserted,
        "skipped_dupe": skipped_dupe,
        "ats_mined": len(ats_boards),
        "new_agencies": new_agencies,
    }
