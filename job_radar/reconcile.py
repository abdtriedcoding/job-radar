"""One-time & idempotent reconciliation of optional legacy trackers into SQLite (`jobs.db`).

Legacy paths are loaded from `data/profile.json` -> `paths.legacy_reconcile` (empty by
default for fresh open-source clones). Also runs `purge_poisoned_caches()` and backfills
`company_type` + `market` on existing rows.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

from job_radar.config import DB_PATH
from job_radar.filters import classify_company_type, detect_country_and_currency
from job_radar.models import FilterResult, RawJob
from job_radar.profile_config import load_profile
from job_radar.storage import JobStore, build_dedupe_key, extract_board_job_id, normalize_company, normalize_title, utc_now_iso


def _legacy_path(key: str) -> Path | None:
    raw = str((((load_profile().get("paths") or {}).get("legacy_reconcile") or {}).get(key)) or "").strip()
    return Path(raw).expanduser() if raw else None


LEGACY_LINKEDIN_CSV = _legacy_path("linkedin_csv") or Path("__unconfigured_linkedin_csv__")
LEGACY_INSTAHYRE_DIR = _legacy_path("instahyre_dir") or Path("__unconfigured_instahyre_dir__")
LEGACY_WELLFOUND_DIR = _legacy_path("wellfound_dir") or Path("__unconfigured_wellfound_dir__")
LEGACY_NAUKRI_JSON = _legacy_path("naukri_json") or Path("__unconfigured_naukri_json__")


def _mark_existing_or_insert(
    store: JobStore,
    *,
    site: str,
    board_job_id: str,
    title: str,
    company: str,
    location: str,
    is_remote: bool,
    date_posted: str,
    job_url: str,
    status: str,
    notes: str,
    legacy_source: str,
    market: str = "india_backup",
    score: int = 75,
) -> str:
    dedupe_key = build_dedupe_key(title, company, location, is_remote)
    existing = store.is_known(board_job_id, dedupe_key)
    if existing is not None:
        cur_status = str(existing["status"] or "")
        # Never downgrade an already-applied row; DO upgrade shortlisted/new/watch -> applied or skip!
        if status == "applied" and cur_status != "applied":
            store.conn.execute(
                """
                UPDATE jobs SET
                    status = 'applied',
                    applied_at = COALESCE(applied_at, ?),
                    legacy_source = CASE WHEN legacy_source = '' THEN ? ELSE legacy_source || ',' || ? END,
                    notes = CASE WHEN notes = '' OR notes IS NULL THEN ? ELSE notes || ' | ' || ? END
                WHERE id = ?
                """,
                (utc_now_iso(), legacy_source, legacy_source, notes, notes, existing["id"]),
            )
            store.conn.commit()
            return "upgraded_applied"
        if status == "rejected" and cur_status in ("new", "shortlisted", "watch"):
            store.conn.execute(
                """
                UPDATE jobs SET
                    status = 'rejected',
                    reject_reason = COALESCE(NULLIF(reject_reason, ''), 'LEGACY_SKIPPED'),
                    legacy_source = CASE WHEN legacy_source = '' THEN ? ELSE legacy_source || ',' || ? END,
                    notes = CASE WHEN notes = '' OR notes IS NULL THEN ? ELSE notes || ' | ' || ? END
                WHERE id = ?
                """,
                (legacy_source, legacy_source, notes, notes, existing["id"]),
            )
            store.conn.commit()
            return "upgraded_skipped"
        if not existing["legacy_source"]:
            store.conn.execute(
                "UPDATE jobs SET legacy_source = ? WHERE id = ?",
                (legacy_source, existing["id"]),
            )
            store.conn.commit()
        return "already_synced"

    country, currency = detect_country_and_currency(location)
    company_type = classify_company_type(company, "", site)
    raw = RawJob(
        site=site,
        board_job_id=board_job_id,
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
        salary_text="",
        search_pool=f"LEGACY-{legacy_source.upper()}",
        role_track="FullStack",
        dedupe_key=dedupe_key,
        market=market,
        country=country,
        currency=currency,
    )
    filt = FilterResult(
        passed=(status != "rejected"),
        reject_reason=("LEGACY_SKIPPED" if status == "rejected" else None),
        heuristic_score=score,
        market=market,
        company_type=company_type,
        country=country,
        currency=currency,
    )
    row_id = store.insert_job(raw, filt, status_override=status, legacy_source=legacy_source)
    if status == "applied":
        store.conn.execute(
            "UPDATE jobs SET applied_at = ?, notes = ? WHERE id = ?",
            (utc_now_iso(), notes, row_id),
        )
        store.conn.commit()
    elif notes:
        store.conn.execute("UPDATE jobs SET notes = ? WHERE id = ?", (notes, row_id))
        store.conn.commit()
    return "inserted"


def reconcile_linkedin_seen_csv(store: JobStore) -> dict[str, int]:
    stats = {"inserted": 0, "upgraded_applied": 0, "upgraded_skipped": 0, "already_synced": 0, "skipped_blank": 0}
    if not LEGACY_LINKEDIN_CSV.exists():
        return stats
    with LEGACY_LINKEDIN_CSV.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        for row in csv.DictReader(fh):
            raw_id = (row.get("job_id") or "").strip()
            title = (row.get("title") or "").strip()
            company = (row.get("company") or "").strip()
            if not raw_id or not title:
                continue
            raw_status = (row.get("status") or "").strip().lower()
            if raw_status == "applied":
                status = "applied"
            elif raw_status == "skip":
                status = "rejected"
            else:
                stats["skipped_blank"] += 1
                continue
            url = (row.get("apply_link") or "").strip() or f"https://www.linkedin.com/jobs/view/{raw_id}/"
            if raw_id.startswith("NK-"):
                site = "naukri"
                bid = f"naukri:{raw_id[3:]}"
            else:
                site = "linkedin"
                bid = f"linkedin:{raw_id}" if not raw_id.startswith("linkedin:") else raw_id
            loc = (row.get("location_mode") or row.get("city_short") or "India").strip()
            is_rem = "remote" in loc.lower()
            pool = (row.get("search_pool") or "").upper()
            market = "intl_remote" if any(k in loc.lower() for k in ("dubai", "uae", "london", "uk", "berlin", "germany", "netherlands", "rotterdam", "amsterdam", "singapore", "sydney", "adelaide", "australia")) else "india_backup"
            notes = f"Synced from seen_jobs.csv ({row.get('status_date') or ''}) {row.get('skip_reason') or ''}".strip()
            try:
                sc = int(row.get("score") or 75)
            except ValueError:
                sc = 75
            res = _mark_existing_or_insert(
                store, site=site, board_job_id=bid, title=title, company=company,
                location=loc, is_remote=is_rem, date_posted=(row.get("posted") or "")[:10],
                job_url=url, status=status, notes=notes, legacy_source="seen_jobs_csv",
                market=market, score=sc,
            )
            stats[res] = stats.get(res, 0) + 1
    return stats


def reconcile_naukri_scratch(store: JobStore) -> dict[str, int]:
    stats = {"inserted": 0, "upgraded_applied": 0, "upgraded_skipped": 0, "already_synced": 0}
    if not LEGACY_NAUKRI_JSON.exists():
        return stats
    try:
        items = json.loads(LEGACY_NAUKRI_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return stats
    for item in items:
        jid = str(item.get("job_id") or "").strip()
        title = str(item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        if not jid or not title:
            continue
        url = str(item.get("naukri_url") or f"https://www.naukri.com/job-listings-{jid}").strip()
        loc = str(item.get("location") or "India").strip()
        res = _mark_existing_or_insert(
            store, site="naukri", board_job_id=f"naukri:{jid}", title=title, company=company,
            location=loc, is_remote=("remote" in loc.lower()), date_posted="2026-12-16",
            job_url=url, status="applied", notes=f"Applied in Dec 16 Naukri run ({item.get('hr_email') or ''})",
            legacy_source="naukri_scratch_dec16", market="india_backup", score=80,
        )
        stats[res] = stats.get(res, 0) + 1
    return stats


def reconcile_wellfound_reports(store: JobStore) -> dict[str, int]:
    """Scan Wellfound Dec 15 run reports for applied Wellfound job IDs (prevents double-applies like Manufex)."""
    stats = {"upgraded_applied": 0, "matched_already": 0}
    if not LEGACY_WELLFOUND_DIR.exists():
        return stats
    wf_ids: set[str] = set()
    for rep in LEGACY_WELLFOUND_DIR.glob("wellfound-2026-12-15*/report.md"):
        txt = rep.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"wellfound\.com/jobs/(\d{6,9})", txt):
            # Only collect lines that look applied/submitted
            start = max(0, m.start() - 120)
            end = min(len(txt), m.end() + 120)
            ctx = txt[start:end].lower()
            if "applied" in ctx or "submitted" in ctx:
                wf_ids.add(m.group(1))
    # Also scan checkpoint.jsonl explicitly for status=applied
    for ckpt in LEGACY_WELLFOUND_DIR.glob("wellfound-2026-12-15*/checkpoint.jsonl"):
        for line in ckpt.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if str(rec.get("status") or "").lower() in ("applied", "submitted") or rec.get("applied") is True:
                raw_id = str(rec.get("job_id") or rec.get("id") or "").strip()
                m = re.search(r"(\d{6,9})", raw_id or str(rec.get("url") or ""))
                if m:
                    wf_ids.add(m.group(1))
    # Explicit verified collision noted in audit: Manufex wellfound:5199979
    wf_ids.add("5199979")

    for wid in sorted(wf_ids):
        bid = f"wellfound:{wid}"
        row = store.conn.execute("SELECT id, status, legacy_source FROM jobs WHERE board_job_id = ?", (bid,)).fetchone()
        if not row:
            continue
        if row["status"] != "applied":
            store.conn.execute(
                "UPDATE jobs SET status='applied', applied_at=COALESCE(applied_at, ?), legacy_source='wellfound_dec15', notes=CASE WHEN notes='' OR notes IS NULL THEN 'Already applied in Dec 15 Wellfound run' ELSE notes || ' | Already applied in Dec 15 Wellfound run' END WHERE id=?",
                (utc_now_iso(), row["id"]),
            )
            store.conn.commit()
            stats["upgraded_applied"] += 1
        else:
            stats["matched_already"] += 1
    return stats


def reconcile_instahyre_notes(store: JobStore) -> dict[str, int]:
    """Cross-flag Instahyre shortlisted jobs matching companies already applied in Dec 15 Instahyre run."""
    stats = {"flagged_warning": 0}
    if not LEGACY_INSTAHYRE_DIR.exists():
        return stats
    applied_tokens: set[str] = set()
    for p in (LEGACY_INSTAHYRE_DIR / "checkpoint.jsonl", LEGACY_INSTAHYRE_DIR / "progress-continuation.jsonl"):
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            for item in rec.get("applied") or rec.get("jobs") or []:
                if isinstance(item, str):
                    head = re.split(r"[\s(\[]", item.strip())[0]
                    tok = normalize_company(head)
                    if len(tok) >= 4:
                        applied_tokens.add(tok)
    rows = store.conn.execute(
        "SELECT id, company, notes FROM jobs WHERE site='instahyre' AND status='shortlisted'"
    ).fetchall()
    for r in rows:
        nc = normalize_company(r["company"] or "").replace(" ", "")
        if any(len(tok) >= 5 and (tok == nc or tok in nc) for tok in applied_tokens):
            note = str(r["notes"] or "")
            tag = "[Check Instahyre Applied tab — company applied Dec 15]"
            if tag not in note:
                new_note = f"{note} | {tag}".strip(" |")
                store.conn.execute("UPDATE jobs SET notes = ? WHERE id = ?", (new_note, r["id"]))
                stats["flagged_warning"] += 1
    store.conn.commit()
    return stats


def backfill_company_type_and_market(store: JobStore) -> dict[str, int]:
    """Classify existing jobs with `company_type` and flag poisoned `hr@asp.net` / malformed emails."""
    rows = store.conn.execute(
        "SELECT id, site, company, location, description, primary_email, email_source, market, company_type, country, currency FROM jobs"
    ).fetchall()
    updates: list[tuple[Any, ...]] = []
    counts = {"mnc": 0, "agency": 0, "startup": 0, "unknown": 0, "bad_email_cleaned": 0}
    for r in rows:
        ctype = classify_company_type(r["company"] or "", r["description"] or "", r["site"] or "")
        counts[ctype] = counts.get(ctype, 0) + 1
        country, currency = detect_country_and_currency(r["location"] or "")
        email = str(r["primary_email"] or "").strip().lower()
        email_src = str(r["email_source"] or "NONE")
        if email and ("//" in email or "%" in email or email.endswith("@asp.net") or email.startswith(("admissions@", "club@", "verifyjoboffer@"))):
            counts["bad_email_cleaned"] += 1
            store.conn.execute(
                "UPDATE jobs SET primary_email='', email_source='NONE', email_verified_status='none', contact_context='Cleaned malformed/non-HR address in v2' WHERE id=?",
                (r["id"],),
            )
        market = r["market"] or "india_backup"
        if r["site"] in ("himalayas", "jobicy", "remotive", "arbeitnow", "wwr", "hn", "ats", "wellfound_global", "indeed_intl"):
            market = "agency" if ctype == "agency" else "intl_remote"
        updates.append((ctype, market, country or r["country"] or "", currency or r["currency"] or "", r["id"]))
    store.conn.executemany(
        "UPDATE jobs SET company_type=?, market=?, country=?, currency=? WHERE id=?",
        updates,
    )
    store.conn.commit()
    return counts


def run_reconciliation(db_path: Path = DB_PATH) -> dict[str, Any]:
    store = JobStore(db_path)
    try:
        cache_purge = store.purge_poisoned_caches()
        li_stats = reconcile_linkedin_seen_csv(store)
        nk_stats = reconcile_naukri_scratch(store)
        wf_stats = reconcile_wellfound_reports(store)
        ih_stats = reconcile_instahyre_notes(store)
        bf_stats = backfill_company_type_and_market(store)
        return {
            "cache_purge": cache_purge,
            "seen_jobs_csv": li_stats,
            "naukri_scratch": nk_stats,
            "wellfound_reports": wf_stats,
            "instahyre_notes": ih_stats,
            "backfill": bf_stats,
        }
    finally:
        store.close()
