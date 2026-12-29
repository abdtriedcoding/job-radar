"""SQLite persistence (WAL mode), TTL caches, agencies CRM, and cross-board deduplication."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, urlparse

from job_radar.models import ContactEnrichment, FilterResult, RawJob

IST = timezone(timedelta(hours=5, minutes=30))

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(pvt\.?|private|ltd\.?|limited|inc\.?|llc|llp|gmbh|plc|pty|bv|ag|corp\.?|corporation|technologies|tech|solutions|india)\b",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_NAUKRI_ID_RE = re.compile(r"-(\d{10,14})(?:$|\?)")

CITY_ALIASES: dict[str, str] = {
    "bengaluru": "bengaluru",
    "bangalore": "bengaluru",
    "hyderabad": "hyderabad",
    "secunderabad": "hyderabad",
    "pune": "pune",
    "new delhi": "delhi",
    "delhi": "delhi",
    "gurugram": "gurugram",
    "gurgaon": "gurugram",
    "greater noida": "noida",
    "noida": "noida",
    "faridabad": "faridabad",
    "chennai": "chennai",
    "navi mumbai": "mumbai",
    "mumbai": "mumbai",
    "thane": "mumbai",
    # International hubs
    "london": "london",
    "manchester": "manchester",
    "berlin": "berlin",
    "munich": "munich",
    "hamburg": "hamburg",
    "amsterdam": "amsterdam",
    "rotterdam": "rotterdam",
    "dubai": "dubai",
    "abu dhabi": "abu dhabi",
    "singapore": "singapore",
    "sydney": "sydney",
    "melbourne": "melbourne",
    "toronto": "toronto",
    "vancouver": "vancouver",
    "new york": "new york",
    "san francisco": "san francisco",
    "austin": "austin",
    "dublin": "dublin",
    "zurich": "zurich",
    "worldwide": "remote",
    "anywhere": "remote",
    "remote": "remote",
}

GENERIC_REGION_CITIES = {"ka", "ts", "tn", "hr", "up", "dl", "mh", "india", "global", "worldwide"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ist_now_date() -> str:
    """Return local calendar date in IST (UTC+5:30) so post-midnight runs aren't shifted back."""
    return datetime.now(IST).strftime("%Y-%m-%d")


def _normalize_followup_str(val: str) -> str:
    s = (val or "").strip()
    if len(s) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    return s


def extract_board_job_id(site: str, job_url: str, fallback_id: str = "") -> str:
    """Extract stable per-board job ID from canonical URLs."""
    site_low = (site or "").lower().strip()
    url = (job_url or "").strip()
    if url:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if site_low in ("indeed", "indeed_intl") and "jk" in qs:
            return f"indeed:{qs['jk'][0]}"
        if site_low == "glassdoor" and "jl" in qs:
            return f"glassdoor:{qs['jl'][0]}"
        if site_low == "naukri":
            m = _NAUKRI_ID_RE.search(url)
            if m:
                return f"naukri:{m.group(1)}"
        if site_low == "linkedin":
            m = re.search(r"/jobs/view/(\d+)", parsed.path)
            if m:
                return f"linkedin:{m.group(1)}"
        if site_low == "linkedin_posts":
            m = re.search(r"(?:urn:li:(?:activity|ugcPost|share):|activity-|ugcPost-)(\d{10,22})", url)
            if m:
                return f"linkedin_posts:{m.group(1)}"
        if site_low == "hirist":
            m = re.search(r"-(\d{5,12})(?:$|\?)", parsed.path)
            if m:
                return f"hirist:{m.group(1)}"
        if site_low == "instahyre":
            m = re.search(r"/job-(\d+)-", parsed.path)
            if m:
                return f"instahyre:{m.group(1)}"
        if site_low in ("wellfound", "wellfound_global"):
            m = re.search(r"/jobs/(\d+)-", parsed.path)
            if m:
                return f"wellfound:{m.group(1)}"
    clean_fb = (fallback_id or "").strip()
    if clean_fb:
        return f"{site_low}:{clean_fb}" if ":" not in clean_fb else clean_fb
    return f"{site_low}:{url}"


def normalize_company(name: str) -> str:
    cleaned = _LEGAL_SUFFIX_RE.sub(" ", (name or "").lower())
    return _NON_ALNUM_RE.sub(" ", cleaned).strip()


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"\([^)]*\)", " ", (title or "").lower())
    return _NON_ALNUM_RE.sub(" ", cleaned).strip()


def canonical_city(location: str, is_remote: bool = False) -> str:
    """Match earliest appearing known city alias instead of dict insertion order."""
    low = (location or "").lower()
    best: tuple[int, str] | None = None
    for alias, canon in CITY_ALIASES.items():
        m = re.search(rf"\b{re.escape(alias)}\b", low)
        if m:
            pos = m.start()
            if best is None or pos < best[0] or (pos == best[0] and len(alias) > 6):
                best = (pos, canon)
    if best is not None:
        return best[1]
    if is_remote:
        return "remote"
    first_part = low.split(",")[0].strip()
    return _NON_ALNUM_RE.sub(" ", first_part).strip() or "global"


def build_prefix_key(title: str, company: str) -> str:
    return f"{normalize_title(title)}|{normalize_company(company)}"


def build_dedupe_key(title: str, company: str, location: str, is_remote: bool = False) -> str:
    """Build cross-platform normalized key: title | company | city."""
    return f"{build_prefix_key(title, company)}|{canonical_city(location, is_remote)}"


def _is_cache_fresh(checked_at: str, max_age_days: int | None) -> bool:
    if max_age_days is None:
        return True
    if not checked_at:
        return False
    try:
        ts = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - ts) <= timedelta(days=max_age_days)
    except ValueError:
        return False


class JobStore:
    """Standalone SQLite job + agency tracker (WAL mode) with cross-board deduplication."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        # WAL + busy_timeout prevent SQLITE_BUSY errors under ThreadingHTTPServer.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_job_id TEXT UNIQUE NOT NULL,
                dedupe_key TEXT NOT NULL,
                site TEXT NOT NULL,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                location TEXT NOT NULL,
                is_remote INTEGER NOT NULL DEFAULT 0,
                date_posted TEXT,
                job_url TEXT NOT NULL,
                job_url_direct TEXT,
                salary_text TEXT,
                role_track TEXT,
                search_pool TEXT,
                description TEXT,
                heuristic_score INTEGER DEFAULT 0,
                matched_keywords TEXT,
                exp_years_min REAL,
                exp_years_max REAL,
                primary_email TEXT,
                all_emails TEXT,
                email_source TEXT,
                company_domain TEXT,
                mx_valid INTEGER DEFAULT 0,
                inferred_candidates TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                reject_reason TEXT,
                repost_count INTEGER NOT NULL DEFAULT 1,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_dedupe_key ON jobs(dedupe_key);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

            CREATE TABLE IF NOT EXISTS mx_cache (
                domain TEXT PRIMARY KEY,
                mx_valid INTEGER NOT NULL,
                mx_records TEXT NOT NULL,
                checked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS site_email_cache (
                domain TEXT PRIMARY KEY,
                emails_json TEXT NOT NULL,
                best_email TEXT NOT NULL,
                contact_context TEXT NOT NULL,
                checked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_tag TEXT UNIQUE NOT NULL,
                run_date TEXT NOT NULL,
                sites TEXT NOT NULL,
                cells_run INTEGER NOT NULL DEFAULT 0,
                raw_scraped INTEGER NOT NULL DEFAULT 0,
                duplicates_skipped INTEGER NOT NULL DEFAULT 0,
                filtered_out INTEGER NOT NULL DEFAULT 0,
                net_new INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS agencies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                slug TEXT UNIQUE NOT NULL,
                website TEXT NOT NULL DEFAULT '',
                domain TEXT NOT NULL DEFAULT '',
                country TEXT NOT NULL DEFAULT '',
                city TEXT NOT NULL DEFAULT '',
                region_currency TEXT NOT NULL DEFAULT 'USD',
                size_band TEXT NOT NULL DEFAULT '',
                stack_tags TEXT NOT NULL DEFAULT '[]',
                careers_url TEXT NOT NULL DEFAULT '',
                ats_hint TEXT NOT NULL DEFAULT '',
                ats_slug TEXT NOT NULL DEFAULT '',
                primary_email TEXT NOT NULL DEFAULT '',
                all_emails TEXT NOT NULL DEFAULT '[]',
                email_source TEXT NOT NULL DEFAULT 'NONE',
                contact_name TEXT NOT NULL DEFAULT '',
                contact_role TEXT NOT NULL DEFAULT '',
                contact_linkedin TEXT NOT NULL DEFAULT '',
                why_good_fit TEXT NOT NULL DEFAULT '',
                pitch_subject TEXT NOT NULL DEFAULT '',
                pitch_body TEXT NOT NULL DEFAULT '',
                gmail_draft_id TEXT NOT NULL DEFAULT '',
                gmail_draft_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'to_pitch',
                followup_at TEXT NOT NULL DEFAULT '',
                pitched_at TEXT NOT NULL DEFAULT '',
                outcome TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_agencies_status ON agencies(status);

            CREATE TABLE IF NOT EXISTS bounced_emails (
                email TEXT PRIMARY KEY,
                company TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contact_waterfall_cache (
                domain TEXT PRIMARY KEY,
                provider TEXT NOT NULL DEFAULT '',
                contact_name TEXT NOT NULL DEFAULT '',
                contact_title TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                verify_status TEXT NOT NULL DEFAULT '',
                freshness_note TEXT NOT NULL DEFAULT '',
                raw_json TEXT NOT NULL DEFAULT '{}',
                checked_at TEXT NOT NULL
            );
            """
        )

        # Safe additive migrations for existing DBs.
        existing_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        migrations = {
            "run_date": "TEXT",
            "llm_score": "INTEGER",
            "verdict": "TEXT",
            "resume_variant": "TEXT",
            "why_fits": "TEXT",
            "blocker_tag": "TEXT",
            "email_subject": "TEXT",
            "email_body": "TEXT",
            "email_sent": "INTEGER NOT NULL DEFAULT 0",
            "notes": "TEXT DEFAULT ''",
            "applied_at": "TEXT",
            "contact_context": "TEXT DEFAULT ''",
            "contact_name": "TEXT DEFAULT ''",
            "contact_title": "TEXT DEFAULT ''",
            "contact_freshness": "TEXT DEFAULT ''",
            "verify_status": "TEXT DEFAULT ''",
            "gmail_draft_id": "TEXT DEFAULT ''",
            "gmail_draft_url": "TEXT DEFAULT ''",
            "draft_staged_at": "TEXT DEFAULT ''",
            "followup_at": "TEXT DEFAULT ''",
            "resume_pdf": "TEXT DEFAULT ''",
            "email_sent_at": "TEXT DEFAULT ''",
            "outcome": "TEXT DEFAULT ''",
            "outcome_at": "TEXT DEFAULT ''",
            # v2 columns
            "market": "TEXT DEFAULT 'india_backup'",
            "company_type": "TEXT DEFAULT 'unknown'",
            "country": "TEXT DEFAULT ''",
            "currency": "TEXT DEFAULT ''",
            "salary_min_usd": "REAL",
            "salary_max_usd": "REAL",
            "work_eligibility": "TEXT DEFAULT ''",
            "visa_contract_type": "TEXT DEFAULT ''",
            "timezone_req": "TEXT DEFAULT ''",
            "source_priority": "INTEGER DEFAULT 1",
            "email_verified_status": "TEXT DEFAULT 'none'",
            "legacy_source": "TEXT DEFAULT ''",
            "prefix_key": "TEXT DEFAULT ''",
        }
        for col, col_type in migrations.items():
            if col not in existing_cols:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {col_type}")

        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_prefix_key ON jobs(prefix_key)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_market ON jobs(market)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company_type ON jobs(company_type)")

        # Fast idempotent backfills
        self.conn.execute(
            "UPDATE jobs SET run_date = substr(first_seen, 1, 10) WHERE run_date IS NULL"
        )
        # Normalize mixed ISO followup timestamps to YYYY-MM-DD
        self.conn.execute(
            "UPDATE jobs SET followup_at = substr(followup_at, 1, 10) "
            "WHERE length(followup_at) > 10 AND followup_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'"
        )
        # Backfill prefix_key from dedupe_key where missing
        self.conn.execute(
            "UPDATE jobs SET prefix_key = substr(dedupe_key, 1, length(dedupe_key) - length(substr(dedupe_key, instr(dedupe_key, '|')))) "
            "WHERE 0"
        )
        missing_prefix = self.conn.execute(
            "SELECT id, dedupe_key FROM jobs WHERE prefix_key = '' OR prefix_key IS NULL"
        ).fetchall()
        if missing_prefix:
            self.conn.executemany(
                "UPDATE jobs SET prefix_key = ? WHERE id = ?",
                [(r["dedupe_key"].rsplit("|", 1)[0], r["id"]) for r in missing_prefix],
            )
        # Backfill email_verified_status
        self.conn.execute(
            """
            UPDATE jobs SET email_verified_status = CASE
                WHEN outcome = 'bounced' THEN 'bounced'
                WHEN email_source IN ('JD_EXTRACTED', 'SITE_HR_EXTRACTED', 'WEB_HR_FOUND') THEN 'verified'
                WHEN email_source IN ('INFERRED_MX_VALID', 'INFERRED_UNVERIFIED') THEN 'guessed'
                ELSE 'none'
            END
            WHERE email_verified_status IS NULL OR email_verified_status = '' OR (email_verified_status = 'none' AND email_source IN ('JD_EXTRACTED', 'SITE_HR_EXTRACTED', 'WEB_HR_FOUND', 'INFERRED_MX_VALID', 'INFERRED_UNVERIFIED'))
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def purge_poisoned_caches(self) -> dict[str, int]:
        """Remove known malformed/bogus cached email and domain entries."""
        cur_site = self.conn.execute(
            """
            DELETE FROM site_email_cache
            WHERE best_email LIKE '%//%'
               OR best_email LIKE '%\\%%' ESCAPE '\\'
               OR emails_json LIKE '%//%'
               OR emails_json LIKE '%\\%%' ESCAPE '\\'
               OR domain IN ('asp.net', 'vb.net', 'next.js', 'node.js', 'nest.js', 'nuxt.js', 'react.js', 'vue.js', 'express.js', 'socket.io', 'three.js')
            """
        )
        cur_mx = self.conn.execute(
            """
            DELETE FROM mx_cache
            WHERE domain IN ('asp.net', 'vb.net', 'next.js', 'node.js', 'nest.js', 'nuxt.js', 'react.js', 'vue.js', 'express.js', 'socket.io', 'three.js')
            """
        )
        self.conn.commit()
        return {"site_email_cache_deleted": cur_site.rowcount, "mx_cache_deleted": cur_mx.rowcount}

    def get_cached_mx(self, domain: str, max_age_days: int | None = 30) -> tuple[bool, list[str]] | None:
        row = self.conn.execute(
            "SELECT mx_valid, mx_records, checked_at FROM mx_cache WHERE domain = ?", (domain.lower(),)
        ).fetchone()
        if not row or not _is_cache_fresh(row["checked_at"], max_age_days):
            return None
        return bool(row["mx_valid"]), json.loads(row["mx_records"])

    def save_cached_mx(self, domain: str, mx_valid: bool, mx_records: list[str]) -> None:
        self.conn.execute(
            """
            INSERT INTO mx_cache (domain, mx_valid, mx_records, checked_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(domain) DO UPDATE SET
                mx_valid = excluded.mx_valid,
                mx_records = excluded.mx_records,
                checked_at = excluded.checked_at
            """,
            (domain.lower(), int(mx_valid), json.dumps(mx_records), utc_now_iso()),
        )
        self.conn.commit()

    def get_cached_site_emails(self, domain: str, max_age_days: int | None = 30) -> tuple[list[str], str, str] | None:
        row = self.conn.execute(
            "SELECT emails_json, best_email, contact_context, checked_at FROM site_email_cache WHERE domain = ?",
            (domain.lower(),),
        ).fetchone()
        if not row or not _is_cache_fresh(row["checked_at"], max_age_days):
            return None
        return json.loads(row["emails_json"] or "[]"), row["best_email"] or "", row["contact_context"] or ""

    def save_cached_site_emails(
        self, domain: str, emails: list[str], best_email: str, contact_context: str
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO site_email_cache (domain, emails_json, best_email, contact_context, checked_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(domain) DO UPDATE SET
                emails_json = excluded.emails_json,
                best_email = excluded.best_email,
                contact_context = excluded.contact_context,
                checked_at = excluded.checked_at
            """,
            (domain.lower(), json.dumps(emails), best_email, contact_context, utc_now_iso()),
        )
        self.conn.commit()

    def is_known(self, board_job_id: str, dedupe_key: str) -> sqlite3.Row | None:
        """Return existing row if seen by board_job_id, dedupe_key, or indexed prefix_key."""
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE board_job_id = ? LIMIT 1", (board_job_id,)
        ).fetchone()
        if row:
            return row
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE dedupe_key = ? LIMIT 1", (dedupe_key,)
        ).fetchone()
        if row:
            return row
        parts = dedupe_key.rsplit("|", 1)
        if len(parts) == 2:
            prefix, city = parts
            if city in GENERIC_REGION_CITIES:
                return self.conn.execute(
                    "SELECT * FROM jobs WHERE prefix_key = ? LIMIT 1", (prefix,)
                ).fetchone()
            for region in GENERIC_REGION_CITIES:
                hit = self.conn.execute(
                    "SELECT * FROM jobs WHERE dedupe_key = ? LIMIT 1", (f"{prefix}|{region}",)
                ).fetchone()
                if hit:
                    return hit
        return None

    def touch_existing(self, row_id: int) -> None:
        self.conn.execute(
            "UPDATE jobs SET last_seen = ?, repost_count = repost_count + 1 WHERE id = ?",
            (utc_now_iso(), row_id),
        )
        self.conn.commit()

    def insert_job(
        self,
        job: RawJob,
        filt: FilterResult,
        contact: ContactEnrichment | None = None,
        *,
        status_override: str | None = None,
        legacy_source: str = "",
        verdict_override: str | None = None,
    ) -> int:
        now = utc_now_iso()
        run_date = ist_now_date()
        status = status_override if status_override else ("new" if filt.passed else "rejected")
        contact = contact or ContactEnrichment(primary_email="")
        prefix_key = job.dedupe_key.rsplit("|", 1)[0] if "|" in job.dedupe_key else build_prefix_key(job.title, job.company)
        cur = self.conn.execute(
            """
            INSERT INTO jobs (
                board_job_id, dedupe_key, prefix_key, site, title, company, location, is_remote,
                date_posted, job_url, job_url_direct, salary_text, role_track, search_pool,
                description, heuristic_score, matched_keywords, exp_years_min, exp_years_max,
                primary_email, all_emails, email_source, company_domain, mx_valid,
                inferred_candidates, contact_context, status, verdict, reject_reason, repost_count,
                first_seen, last_seen, run_date,
                market, company_type, country, currency, salary_min_usd, salary_max_usd,
                work_eligibility, visa_contract_type, timezone_req, source_priority,
                email_verified_status, legacy_source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job.board_job_id,
                job.dedupe_key,
                prefix_key,
                job.site,
                job.title,
                job.company,
                job.location,
                int(job.is_remote),
                job.date_posted,
                job.job_url,
                job.job_url_direct,
                job.salary_text,
                job.role_track,
                job.search_pool,
                filt.clean_description or job.description,
                filt.heuristic_score,
                json.dumps(filt.matched_keywords),
                filt.exp_years_min,
                filt.exp_years_max,
                contact.primary_email,
                json.dumps(contact.all_emails),
                contact.email_source,
                contact.company_domain,
                int(contact.mx_valid),
                json.dumps(contact.inferred_candidates),
                contact.contact_context,
                status,
                verdict_override,
                filt.reject_reason,
                now,
                now,
                run_date,
                filt.market or job.market,
                filt.company_type,
                filt.country or job.country,
                filt.currency or job.currency,
                filt.salary_min_usd,
                filt.salary_max_usd,
                filt.work_eligibility,
                filt.visa_contract_type,
                filt.timezone_req,
                job.source_priority,
                contact.email_verified_status,
                legacy_source,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def upsert_agency(self, agency: dict[str, Any]) -> int:
        """Insert or update a boutique agency record (never overwrites user status/notes/drafts)."""
        now = utc_now_iso()
        slug = str(agency.get("slug") or re.sub(r"[^a-z0-9]+", "-", str(agency.get("name") or "").lower()).strip("-"))
        stack_val = agency.get("stack_tags") or []
        stack_json = stack_val if isinstance(stack_val, str) else json.dumps(stack_val)
        emails_val = agency.get("all_emails") or []
        emails_json = emails_val if isinstance(emails_val, str) else json.dumps(emails_val)

        cur = self.conn.execute(
            """
            INSERT INTO agencies (
                name, slug, website, domain, country, city, region_currency, size_band,
                stack_tags, careers_url, ats_hint, ats_slug, primary_email, all_emails,
                email_source, contact_name, contact_role, contact_linkedin, why_good_fit,
                pitch_subject, pitch_body, source_url, verified_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                website = CASE WHEN excluded.website != '' THEN excluded.website ELSE agencies.website END,
                domain = CASE WHEN excluded.domain != '' THEN excluded.domain ELSE agencies.domain END,
                country = CASE WHEN excluded.country != '' THEN excluded.country ELSE agencies.country END,
                city = CASE WHEN excluded.city != '' THEN excluded.city ELSE agencies.city END,
                region_currency = CASE WHEN excluded.region_currency != '' THEN excluded.region_currency ELSE agencies.region_currency END,
                size_band = CASE WHEN excluded.size_band != '' THEN excluded.size_band ELSE agencies.size_band END,
                stack_tags = CASE WHEN excluded.stack_tags != '[]' THEN excluded.stack_tags ELSE agencies.stack_tags END,
                careers_url = CASE WHEN excluded.careers_url != '' THEN excluded.careers_url ELSE agencies.careers_url END,
                ats_hint = CASE WHEN excluded.ats_hint != '' THEN excluded.ats_hint ELSE agencies.ats_hint END,
                ats_slug = CASE WHEN excluded.ats_slug != '' THEN excluded.ats_slug ELSE agencies.ats_slug END,
                primary_email = CASE WHEN agencies.primary_email = '' AND excluded.primary_email != '' THEN excluded.primary_email ELSE agencies.primary_email END,
                all_emails = CASE WHEN agencies.all_emails = '[]' AND excluded.all_emails != '[]' THEN excluded.all_emails ELSE agencies.all_emails END,
                email_source = CASE WHEN agencies.email_source IN ('', 'NONE') AND excluded.email_source != 'NONE' THEN excluded.email_source ELSE agencies.email_source END,
                why_good_fit = CASE WHEN excluded.why_good_fit != '' THEN excluded.why_good_fit ELSE agencies.why_good_fit END,
                source_url = CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE agencies.source_url END,
                verified_at = CASE WHEN excluded.verified_at != '' THEN excluded.verified_at ELSE agencies.verified_at END,
                updated_at = excluded.updated_at
            """,
            (
                str(agency.get("name") or "").strip(),
                slug,
                str(agency.get("website") or "").strip(),
                str(agency.get("domain") or "").strip(),
                str(agency.get("country") or "").strip(),
                str(agency.get("city") or "").strip(),
                str(agency.get("region_currency") or "USD").strip(),
                str(agency.get("size_band") or "").strip(),
                stack_json,
                str(agency.get("careers_url") or "").strip(),
                str(agency.get("ats_hint") or "").strip(),
                str(agency.get("ats_slug") or "").strip(),
                str(agency.get("primary_email") or "").strip(),
                emails_json,
                str(agency.get("email_source") or "NONE").strip(),
                str(agency.get("contact_name") or "").strip(),
                str(agency.get("contact_role") or "").strip(),
                str(agency.get("contact_linkedin") or "").strip(),
                str(agency.get("why_good_fit") or "").strip(),
                str(agency.get("pitch_subject") or "").strip(),
                str(agency.get("pitch_body") or "").strip(),
                str(agency.get("source_url") or "").strip(),
                str(agency.get("verified_at") or "").strip(),
                now,
                now,
            ),
        )
        self.conn.commit()
        row = self.conn.execute("SELECT id FROM agencies WHERE slug = ?", (slug,)).fetchone()
        return int(row["id"]) if row else int(cur.lastrowid)

    def update_agency(self, agency_id: int, **fields: Any) -> int:
        allowed = {
            "status", "notes", "followup_at", "outcome", "primary_email", "all_emails", "email_source",
            "contact_name", "contact_role", "contact_linkedin", "pitch_subject", "pitch_body",
            "gmail_draft_id", "gmail_draft_url", "pitched_at", "careers_url", "ats_hint", "ats_slug",
            "domain", "website", "verified_at", "source_url",
        }
        updates: list[str] = []
        params: list[object] = []
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "followup_at":
                v = _normalize_followup_str(str(v))
            updates.append(f"{k} = ?")
            params.append(v)
        if fields.get("status") == "pitched" and "pitched_at" not in fields:
            updates.append("pitched_at = CASE WHEN pitched_at = '' THEN ? ELSE pitched_at END")
            params.append(utc_now_iso())
        if not updates:
            return 0
        updates.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(agency_id)
        cur = self.conn.execute(f"UPDATE agencies SET {', '.join(updates)} WHERE id = ?", params)
        self.conn.commit()
        return cur.rowcount

    def record_daily_run(
        self,
        run_tag: str,
        sites: list[str],
        cells_run: int,
        raw_scraped: int,
        duplicates_skipped: int,
        filtered_out: int,
        net_new: int,
    ) -> None:
        now = utc_now_iso()
        self.conn.execute(
            """
            INSERT INTO daily_runs (
                run_tag, run_date, sites, cells_run, raw_scraped,
                duplicates_skipped, filtered_out, net_new, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_tag) DO UPDATE SET
                raw_scraped = excluded.raw_scraped,
                duplicates_skipped = excluded.duplicates_skipped,
                filtered_out = excluded.filtered_out,
                net_new = excluded.net_new
            """,
            (
                run_tag,
                ist_now_date(),
                json.dumps(sites),
                cells_run,
                raw_scraped,
                duplicates_skipped,
                filtered_out,
                net_new,
                now,
            ),
        )
        self.conn.commit()

    def apply_curation(
        self,
        job_id: int,
        verdict: str,
        llm_score: int,
        resume_variant: str = "",
        why_fits: str = "",
        blocker_tag: str = "",
        email_subject: str = "",
        email_body: str = "",
        company_type: str | None = None,
    ) -> None:
        status = "shortlisted" if verdict == "APPLY" else ("watch" if verdict == "WATCH" else "skipped")
        if company_type:
            self.conn.execute(
                """
                UPDATE jobs SET
                    verdict = ?, llm_score = ?, resume_variant = ?, why_fits = ?,
                    blocker_tag = ?, email_subject = ?, email_body = ?, company_type = ?,
                    status = CASE WHEN status IN ('applied', 'skipped') THEN status ELSE ? END
                WHERE id = ?
                """,
                (verdict, llm_score, resume_variant, why_fits, blocker_tag, email_subject, email_body, company_type, status, job_id),
            )
        else:
            self.conn.execute(
                """
                UPDATE jobs SET
                    verdict = ?, llm_score = ?, resume_variant = ?, why_fits = ?,
                    blocker_tag = ?, email_subject = ?, email_body = ?,
                    status = CASE WHEN status IN ('applied', 'skipped') THEN status ELSE ? END
                WHERE id = ?
                """,
                (verdict, llm_score, resume_variant, why_fits, blocker_tag, email_subject, email_body, status, job_id),
            )
        self.conn.commit()

    def update_tracking(
        self,
        job_id: int,
        *,
        status: str | None = None,
        email_sent: bool | None = None,
        notes: str | None = None,
        followup_at: str | None = None,
        email_subject: str | None = None,
        email_body: str | None = None,
        gmail_draft_id: str | None = None,
        gmail_draft_url: str | None = None,
        draft_staged_at: str | None = None,
        resume_pdf: str | None = None,
        outcome: str | None = None,
    ) -> None:
        updates: list[str] = []
        params: list[object] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
            if status == "applied":
                updates.append("applied_at = COALESCE(applied_at, ?)")
                params.append(utc_now_iso())
        if email_sent is not None:
            updates.append("email_sent = ?")
            params.append(int(email_sent))
            if email_sent:
                updates.append("email_sent_at = CASE WHEN email_sent_at = '' OR email_sent_at IS NULL THEN ? ELSE email_sent_at END")
                params.append(utc_now_iso())
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)
        if followup_at is not None:
            updates.append("followup_at = ?")
            params.append(_normalize_followup_str(followup_at))
        if email_subject is not None:
            updates.append("email_subject = ?")
            params.append(email_subject)
        if email_body is not None:
            updates.append("email_body = ?")
            params.append(email_body)
        if gmail_draft_id is not None:
            updates.append("gmail_draft_id = ?")
            params.append(gmail_draft_id)
        if gmail_draft_url is not None:
            updates.append("gmail_draft_url = ?")
            params.append(gmail_draft_url)
        if draft_staged_at is not None:
            updates.append("draft_staged_at = ?")
            params.append(draft_staged_at)
        if resume_pdf is not None:
            updates.append("resume_pdf = ?")
            params.append(resume_pdf)
        if outcome is not None:
            updates.append("outcome = ?")
            params.append(outcome)
            if outcome:
                updates.append("outcome_at = ?")
                params.append(utc_now_iso())
            if outcome == "bounced":
                updates.append("email_verified_status = 'bounced'")
        if not updates:
            return
        params.append(job_id)
        self.conn.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE id = ?", params)
        self.conn.commit()

    def update_status(self, identifier: str, new_status: str) -> int:
        cur = self.conn.execute(
            "UPDATE jobs SET status = ? WHERE board_job_id = ? OR CAST(id AS TEXT) = ?",
            (new_status, identifier, identifier),
        )
        self.conn.commit()
        return cur.rowcount

    def export_csv(self, out_path: Path, statuses: Iterable[str] | None = None) -> int:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            rows = self.conn.execute(
                f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY heuristic_score DESC, last_seen DESC",
                tuple(statuses),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM jobs ORDER BY heuristic_score DESC, last_seen DESC"
            ).fetchall()

        fieldnames = [
            "id", "board_job_id", "site", "market", "company_type", "work_eligibility",
            "title", "company", "location", "country", "is_remote",
            "date_posted", "role_track", "heuristic_score", "salary_text", "currency",
            "salary_max_usd", "primary_email", "email_source", "email_verified_status",
            "company_domain", "mx_valid", "job_url", "job_url_direct", "status",
            "reject_reason", "legacy_source", "repost_count", "first_seen", "last_seen",
        ]
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: row[k] if k in row.keys() else "" for k in fieldnames})
        return len(rows)
