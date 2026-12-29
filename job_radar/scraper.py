"""Market-aware JobSpy + intl API/ATS + connector scraper wrapper (v2)."""

from __future__ import annotations

import json
import logging
import math
import random
import time
from pathlib import Path
from typing import Any

from jobspy import scrape_jobs
from jobspy.model import DescriptionFormat, ScraperInput, Site
from jobspy.naukri import Naukri
from jobspy.util import TLSRotating, create_session

from job_radar.config import (
    CONNECTOR_SITES,
    DEFAULT_LOCATIONS,
    GLASSDOOR_QUERIES,
    HIRIST_QUERIES,
    INDEED_QUERIES,
    INSTAHYRE_QUERIES,
    INTL_API_SITES,
    INTL_INDEED_MARKETS,
    INTL_INDEED_QUERY,
    INTL_INDEED_SITE,
    JITTER_RANGE_SEC,
    LINKEDIN_CORE_HUB_CODES,
    LINKEDIN_HUB_QUERY_CODES,
    LINKEDIN_INTL_POOLS,
    LINKEDIN_POSTS_SITE,
    LINKEDIN_QUERIES,
    MAX_RETRIES_PER_CELL,
    NAUKRI_CELL_JITTER_SEC,
    NAUKRI_DETAIL_JITTER_SEC,
    NAUKRI_DETAIL_MAX_CONSECUTIVE_MISSES,
    NAUKRI_QUERIES,
    RETRY_BACKOFF_BASE_SEC,
    WELLFOUND_QUERIES,
    RunConfig,
)
from job_radar.connectors import scrape_connector_cell
from job_radar.intl_connectors import run_intl_source
from job_radar.linkedin_connector import reset_linkedin_circuit
from job_radar.linkedin_posts_connector import scrape_linkedin_posts
from job_radar.models import RawJob
from job_radar.storage import build_dedupe_key, extract_board_job_id

log = logging.getLogger(__name__)


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"nan", "none", "nat"} else text


def _format_salary(row: dict[str, Any]) -> str:
    min_amt = row.get("min_amount")
    max_amt = row.get("max_amount")
    currency = _clean_str(row.get("currency"))
    interval = _clean_str(row.get("interval"))
    has_min = min_amt is not None and not (isinstance(min_amt, float) and math.isnan(min_amt))
    has_max = max_amt is not None and not (isinstance(max_amt, float) and math.isnan(max_amt))
    if not has_min and not has_max:
        return ""
    lo = f"{min_amt:,.0f}" if has_min else "?"
    hi = f"{max_amt:,.0f}" if has_max else "?"
    return f"{currency} {lo}-{hi} {interval}".strip()


def _parse_str_list(value: Any) -> list[str]:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if _clean_str(v)]
    text = _clean_str(value)
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def normalize_dataframe_row(
    row: dict[str, Any],
    search_pool: str,
    role_track: str,
    *,
    market: str = "india_backup",
    country: str = "",
    currency: str = "",
    source_priority: int = 1,
) -> RawJob:
    site = _clean_str(row.get("site")).lower()
    job_url = _clean_str(row.get("job_url"))
    board_id = extract_board_job_id(site, job_url, _clean_str(row.get("id")))
    title = _clean_str(row.get("title"))
    company = _clean_str(row.get("company"))
    location = _clean_str(row.get("location"))
    is_remote = bool(row.get("is_remote")) if row.get("is_remote") is not None else False
    return RawJob(
        site=site,
        board_job_id=board_id,
        title=title,
        company=company,
        location=location,
        is_remote=is_remote,
        date_posted=_clean_str(row.get("date_posted")),
        job_url=job_url,
        job_url_direct=_clean_str(row.get("job_url_direct")),
        company_url=_clean_str(row.get("company_url")),
        company_url_direct=_clean_str(row.get("company_url_direct")),
        description=_clean_str(row.get("description")),
        salary_text=_format_salary(row),
        salary_source=_clean_str(row.get("salary_source")),
        experience_range=_clean_str(row.get("experience_range")),
        skills=_parse_str_list(row.get("skills")),
        emails_from_board=[e.lower() for e in _parse_str_list(row.get("emails"))],
        search_pool=search_pool,
        role_track=role_track,
        dedupe_key=build_dedupe_key(title, company, location, is_remote),
        market=market,
        country=country,
        currency=_clean_str(row.get("currency")) or currency,
        source_priority=source_priority,
    )


def _matches_query_filter(code: str, query_codes: tuple[str, ...] | None) -> bool:
    if not query_codes:
        return True
    upper = code.upper()
    if upper in query_codes:
        return True
    parts = set(upper.split("_"))
    if parts & set(query_codes):
        return True
    return upper == "CORE" and bool({"FS", "FE", "BE", "SWE", "MERN"} & set(query_codes))


def build_search_cells(config: RunConfig) -> list[dict[str, Any]]:
    """Build market-aware (site, location, query) matrix.

    By default runs fast international APIs/ATS/Wellfound Global + multi-country
    Indeed + India backup boards, skipping slow Playwright LinkedIn guest unless
    explicitly enabled (`--with-linkedin` or `--sites linkedin`).
    """
    locations = [
        loc for loc in DEFAULT_LOCATIONS
        if not config.location_codes or loc["code"] in config.location_codes
    ]
    site_query_map = {
        "indeed": INDEED_QUERIES,
        "glassdoor": GLASSDOOR_QUERIES,
        "naukri": NAUKRI_QUERIES,
        "hirist": HIRIST_QUERIES,
        "instahyre": INSTAHYRE_QUERIES,
        "wellfound": WELLFOUND_QUERIES,
        "linkedin": LINKEDIN_QUERIES,
    }

    cells: list[dict[str, Any]] = []

    # 1. Fast international API / RSS / ATS / Wellfound Global sources (one cell per source)
    if config.market_scope in ("all", "intl"):
        for site in config.sites:
            site_low = site.lower()
            if site_low in INTL_API_SITES:
                cells.append(
                    {
                        "site": site_low,
                        "search_pool": f"INTL-{site_low.upper()}",
                        "role_track": "FullStack",
                        "search_term": site_low,
                        "location": "Worldwide Remote",
                        "is_remote": True,
                        "results_wanted": 150,
                        "fetch_description": False,
                        "market": "intl_remote",
                    }
                )
            elif site_low == INTL_INDEED_SITE:
                for mkt in INTL_INDEED_MARKETS:
                    code = str(mkt["code"])
                    wanted = config.results_per_cell if config.results_per_cell is not None else int(mkt["results_wanted"])
                    is_rem = str(mkt["location"]).lower() == "remote"
                    cells.append(
                        {
                            "site": INTL_INDEED_SITE,
                            "search_pool": f"INDEED-{code}",
                            "role_track": "FullStack",
                            "search_term": INTL_INDEED_QUERY,
                            "location": str(mkt["location"]),
                            "country_indeed": str(mkt["country_indeed"]),
                            "currency": str(mkt["currency"]),
                            "country": code,
                            "is_remote": is_rem,
                            "results_wanted": wanted,
                            "fetch_description": True,
                            "market": "intl_remote",
                        }
                    )

    # 2. Optional LinkedIn guest cells (only when --with-linkedin or explicitly listed in --sites)
    for site in config.sites:
        site_low = site.lower()
        if site_low != "linkedin":
            continue
        if config.market_scope in ("all", "intl") and not config.location_codes:
            for loc_code, loc_str, is_rem, allowed_codes in LINKEDIN_INTL_POOLS:
                for q in LINKEDIN_QUERIES:
                    q_code = str(q["code"])
                    if q_code not in allowed_codes or not _matches_query_filter(q_code, config.query_codes):
                        continue
                    cells.append(
                        {
                            "site": "linkedin",
                            "search_pool": f"LI-{loc_code}-{q_code}",
                            "role_track": str(q["role_track"]),
                            "search_term": str(q["search_term"]),
                            "location": loc_str,
                            "is_remote": is_rem,
                            "linkedin_remote_only": is_rem,
                            "results_wanted": config.results_per_cell or 120,
                            "fetch_description": False,
                            "market": "intl_remote",
                        }
                    )
        if config.market_scope in ("all", "india") and not config.location_codes:
            li_pools: list[tuple[str, str, bool, tuple[str, ...] | None, int | None]] = [
                ("REM", "India", True, None, None),
                ("IN", "India", False, None, None),
            ]
            loc_by_code = {str(loc["code"]): loc for loc in DEFAULT_LOCATIONS}
            for hub_code in LINKEDIN_CORE_HUB_CODES:
                loc_obj = loc_by_code.get(hub_code)
                if loc_obj:
                    li_pools.append(
                        (
                            hub_code,
                            str(loc_obj.get("linkedin_location") or loc_obj["indeed_location"]),
                            False,
                            LINKEDIN_HUB_QUERY_CODES,
                            150,
                        )
                    )
            for loc_code, loc_str, is_rem, allowed_codes, hub_cap in li_pools:
                for q in LINKEDIN_QUERIES:
                    q_code = str(q["code"])
                    if allowed_codes is not None and q_code not in allowed_codes:
                        continue
                    if not _matches_query_filter(q_code, config.query_codes):
                        continue
                    default_wanted = hub_cap if hub_cap is not None else int(q.get("results_wanted", 150))
                    cells.append(
                        {
                            "site": "linkedin",
                            "search_pool": f"LI-{loc_code}-{q_code}",
                            "role_track": str(q["role_track"]),
                            "search_term": str(q["search_term"]),
                            "location": loc_str,
                            "is_remote": is_rem,
                            "linkedin_remote_only": is_rem,
                            "results_wanted": config.results_per_cell or default_wanted,
                            "fetch_description": False,
                            "market": "india_backup",
                        }
                    )

    # 3. India backup connectors & JobSpy boards
    if config.market_scope in ("all", "india"):
        for site in config.sites:
            site_low = site.lower()
            if site_low not in CONNECTOR_SITES or site_low == "linkedin":
                continue
            queries = site_query_map.get(site_low, ())
            for q in queries:
                q_code = str(q["code"])
                if not _matches_query_filter(q_code, config.query_codes):
                    continue
                default_wanted = int(q.get("results_wanted", 50))
                cells.append(
                    {
                        "site": site_low,
                        "search_pool": f"{site_low[:2].upper()}-IN-{q_code}",
                        "role_track": str(q["role_track"]),
                        "search_term": str(q["search_term"]),
                        "location": "India",
                        "is_remote": False,
                        "results_wanted": config.results_per_cell or default_wanted,
                        "fetch_description": False,
                        "market": "india_backup",
                    }
                )

        for loc in locations:
            tier = str(loc["tier"])
            loc_code = str(loc["code"])
            is_remote = bool(loc["is_remote"])
            for site in config.sites:
                site_low = site.lower()
                if site_low in INTL_API_SITES or site_low == INTL_INDEED_SITE or site_low == LINKEDIN_POSTS_SITE:
                    continue
                if site_low == "linkedin":
                    if not config.location_codes:
                        continue
                    for q in LINKEDIN_QUERIES:
                        q_code = str(q["code"])
                        if not _matches_query_filter(q_code, config.query_codes):
                            continue
                        cells.append(
                            {
                                "site": "linkedin",
                                "search_pool": f"LI-{loc_code}-{q_code}",
                                "role_track": str(q["role_track"]),
                                "search_term": str(q["search_term"]),
                                "location": str(loc.get("linkedin_location") or loc["indeed_location"]),
                                "is_remote": is_remote,
                                "linkedin_remote_only": is_remote,
                                "results_wanted": config.results_per_cell or int(q.get("results_wanted", 100)),
                                "fetch_description": False,
                                "market": "india_backup",
                            }
                        )
                    continue
                if site_low in CONNECTOR_SITES:
                    continue
                queries = site_query_map.get(site_low) or GLASSDOOR_QUERIES
                loc_str = str(loc.get(f"{site_low}_location") or loc["indeed_location"])
                for q in queries:
                    tiers = tuple(q.get("tiers", ("CORE", "A", "B", "C")))  # type: ignore[arg-type]
                    if tier not in tiers:
                        continue
                    q_code = str(q["code"])
                    if not _matches_query_filter(q_code, config.query_codes):
                        continue
                    results_by_tier = q.get("results_by_tier")
                    default_wanted = (
                        int(results_by_tier[tier])  # type: ignore[index]
                        if isinstance(results_by_tier, dict) and tier in results_by_tier
                        else int(q.get("results_wanted", 50))
                    )
                    cells.append(
                        {
                            "site": site_low,
                            "search_pool": f"{site_low[:2].upper()}-{loc_code}-{q_code}",
                            "role_track": str(q["role_track"]),
                            "search_term": str(q["search_term"]),
                            "location": loc_str,
                            "is_remote": is_remote,
                            "results_wanted": config.results_per_cell or default_wanted,
                            "fetch_description": site_low != "naukri",
                            "market": "india_backup",
                        }
                    )

    # 2b. Optional read-only LinkedIn Posts (Home Feed Recent + Content Search, no post cap)
    if LINKEDIN_POSTS_SITE in [s.lower() for s in config.sites]:
        cells.append(
            {
                "site": LINKEDIN_POSTS_SITE,
                "search_pool": "LI-POSTS",
                "role_track": "FullStack",
                "search_term": "linkedin_posts",
                "location": "Remote / Global",
                "is_remote": True,
                "results_wanted": 0,  # Uncapped
                "fetch_description": False,
                "market": "intl_remote",
            }
        )

    if config.max_cells is not None:
        return cells[: config.max_cells]
    return cells


def scrape_cell_with_retry(cell: dict[str, Any], config: RunConfig, db_path: Path | None = None) -> tuple[list[RawJob], dict[str, str]]:
    """Run one (site, query, location) scrape with backoff and clean routing."""
    site = cell["site"]
    if site == LINKEDIN_POSTS_SITE:
        known_ids: set[str] | None = None
        if db_path is not None and db_path.exists():
            try:
                import sqlite3
                with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _c:
                    known_ids = {
                        r[0]
                        for r in _c.execute(
                            "SELECT board_job_id FROM jobs WHERE site = 'linkedin_posts' AND board_job_id IS NOT NULL"
                        ).fetchall()
                    }
            except Exception:
                known_ids = None
        jobs, stats = scrape_linkedin_posts(
            config,
            headless=not config.linkedin_posts_headed,
            known_ids=known_ids,
        )
        errs = {"linkedin_posts": str(stats["error"])} if stats.get("error") else {}
        return jobs, errs
    if site in INTL_API_SITES:
        return run_intl_source(site, config, db_path=db_path)
    if site in CONNECTOR_SITES:
        return scrape_connector_cell(cell, config)

    actual_jobspy_site = "indeed" if site == INTL_INDEED_SITE else site
    country_indeed = str(cell.get("country_indeed") or "India")
    market = str(cell.get("market") or "india_backup")
    curr = str(cell.get("currency") or ("INR" if market == "india_backup" else ""))
    country = str(cell.get("country") or ("IN" if market == "india_backup" else ""))

    kwargs: dict[str, Any] = {
        "site_name": [actual_jobspy_site],
        "search_term": cell["search_term"],
        "location": cell["location"],
        "is_remote": cell["is_remote"],
        "results_wanted": cell["results_wanted"],
        "hours_old": config.hours_old,
        "country_indeed": country_indeed,
        "fetch_description": cell["fetch_description"],
        "verbose": 0,
    }
    if config.proxies:
        kwargs["proxies"] = list(config.proxies)
    if actual_jobspy_site == "google":
        kwargs["google_search_term"] = f"{cell['search_term']} jobs in {cell['location']}"

    last_errors: dict[str, str] = {}
    for attempt in range(MAX_RETRIES_PER_CELL + 1):
        try:
            df = scrape_jobs(**kwargs)
            errors = getattr(df, "attrs", {}).get("errors", {}) or {}
            if len(df) > 0:
                jobs = [
                    normalize_dataframe_row(
                        row, cell["search_pool"], cell["role_track"],
                        market=market, country=country, currency=curr,
                        source_priority=(2 if market == "intl_remote" else 1),
                    )
                    for row in df.to_dict(orient="records")
                ]
                return jobs, {str(k): str(v) for k, v in errors.items()}
            if errors and any(code in str(v) for v in errors.values() for code in ("429", "403", "406")):
                last_errors = {str(k): str(v) for k, v in errors.items()}
                if attempt < MAX_RETRIES_PER_CELL:
                    sleep_s = RETRY_BACKOFF_BASE_SEC * (2**attempt) + random.uniform(0.5, 2.0)
                    log.warning("Rate limited on %s (%s); backing off %.1fs", cell["search_pool"], last_errors, sleep_s)
                    time.sleep(sleep_s)
                    continue
            return [], {str(k): str(v) for k, v in errors.items()}
        except Exception as exc:  # noqa: BLE001
            last_errors = {site: f"{type(exc).__name__}: {exc}"}
            if attempt < MAX_RETRIES_PER_CELL:
                sleep_s = RETRY_BACKOFF_BASE_SEC * (2**attempt) + random.uniform(0.5, 2.0)
                log.warning("Error on %s (%s); retrying in %.1fs", cell["search_pool"], exc, sleep_s)
                time.sleep(sleep_s)
    return [], last_errors


def fetch_naukri_details_for_survivors(jobs: list[RawJob], config: RunConfig) -> int:
    """Stage 2: fetch full Naukri descriptions gracefully (stops fast on 406 recaptcha)."""
    naukri_targets = [j for j in jobs if j.site == "naukri" and not j.description and ":" in j.board_job_id]
    if not naukri_targets:
        return 0

    try:
        scraper = Naukri()
        scraper_kwargs: dict[str, Any] = {
            "site_name": [Site.NAUKRI],
            "description_format": DescriptionFormat.MARKDOWN,
            "fetch_description": True,
        }
        if config.proxies:
            scraper_kwargs["proxies"] = list(config.proxies)
        scraper.scraper_input = ScraperInput(**scraper_kwargs)
        scraper.session = create_session(TLSRotating(scraper.scraper_input.proxies), scraper.scraper_input)
    except Exception as exc:  # noqa: BLE001
        log.warning("Naukri detail scraper init failed (%s); falling back to SRP-only data", exc)
        return 0

    fetched = 0
    consecutive_misses = 0
    for idx, job in enumerate(naukri_targets):
        if idx > 0:
            time.sleep(random.uniform(*NAUKRI_DETAIL_JITTER_SEC))
        raw_id = job.board_job_id.split(":", 1)[1]
        try:
            result = scraper._fetch_details(raw_id)
        except Exception:  # noqa: BLE001
            result = None
        if result is None:
            consecutive_misses += 1
            if consecutive_misses >= NAUKRI_DETAIL_MAX_CONSECUTIVE_MISSES:
                log.warning(
                    "Aborting Naukri detail fetch after %d consecutive 406/misses; %d survivors keep SRP data",
                    consecutive_misses, len(naukri_targets) - idx,
                )
                break
            if consecutive_misses >= 2:
                time.sleep(5.0)
            continue

        consecutive_misses = 0
        _, details = result
        desc = _clean_str(details.get("description"))
        if desc:
            job.description = desc
        direct_url = _clean_str(details.get("job_url_direct"))
        if direct_url:
            job.job_url_direct = direct_url
        emails = [e.lower() for e in _parse_str_list(details.get("emails"))]
        if emails:
            job.emails_from_board = list(dict.fromkeys([*job.emails_from_board, *emails]))
        fetched += 1
        log.info("Naukri detail [%d/%d] %s -> %d chars", idx + 1, len(naukri_targets), job.board_job_id, len(desc))

    return fetched


def run_scrape(config: RunConfig, checkpoint_path: Path, db_path: Path | None = None) -> tuple[list[RawJob], list[dict[str, Any]]]:
    """Scrape all configured cells with randomized jitter and incremental checkpointing."""
    reset_linkedin_circuit()
    cells = build_search_cells(config)
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    all_jobs: list[RawJob] = []
    cell_stats: list[dict[str, Any]] = []
    done_pools: set[str] = set()

    if checkpoint_path.exists():
        try:
            with checkpoint_path.open("r", encoding="utf-8") as ckpt_in:
                for line in ckpt_in:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    stage = rec.get("stage")
                    if stage == "cell":
                        stat = {k: v for k, v in rec.items() if k != "stage"}
                        if stat.get("count", 0) <= 0:
                            continue
                        done_pools.add(str(stat.get("search_pool")))
                        cell_stats.append(stat)
                    elif stage == "raw" and str(rec.get("search_pool")) in done_pools:
                        fields = {k: rec[k] for k in RawJob.__dataclass_fields__ if k in rec}
                        try:
                            all_jobs.append(RawJob(**fields))
                        except Exception:  # noqa: BLE001
                            continue
            if done_pools:
                log.info("Resuming run: %d cells already in checkpoint, %d raw rows loaded", len(done_pools), len(all_jobs))
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not read existing checkpoint %s: %s", checkpoint_path, exc)

    with checkpoint_path.open("a", encoding="utf-8") as ckpt:
        for idx, cell in enumerate(cells):
            if cell["search_pool"] in done_pools:
                continue
            if idx > 0:
                if cell["site"] in INTL_API_SITES:
                    time.sleep(random.uniform(0.3, 0.7))
                elif cell["site"] == "naukri":
                    time.sleep(random.uniform(*NAUKRI_CELL_JITTER_SEC))
                else:
                    time.sleep(random.uniform(*JITTER_RANGE_SEC))
            jobs, errors = scrape_cell_with_retry(cell, config, db_path=db_path)
            stat = {
                "search_pool": cell["search_pool"],
                "site": cell["site"],
                "location": cell["location"],
                "results_wanted": cell["results_wanted"],
                "count": len(jobs),
                "errors": errors,
            }
            cell_stats.append(stat)
            ckpt.write(json.dumps({"stage": "cell", **stat}) + "\n")
            for job in jobs:
                ckpt.write(json.dumps({"stage": "raw", **job.to_dict()}) + "\n")
            ckpt.flush()
            all_jobs.extend(jobs)
            log.info(
                "[%d/%d] %s (wanted=%s) -> %d rows%s",
                idx + 1, len(cells), cell["search_pool"], cell["results_wanted"], len(jobs),
                f" (err: {errors})" if errors else "",
            )

    return all_jobs, cell_stats
