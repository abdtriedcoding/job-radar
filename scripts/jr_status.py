r"""Read-only Job Radar diagnostic & funnel status helper (replaces ad-hoc inline PowerShell SQL).

Usage:
    .\.venv\Scripts\python.exe scripts\jr_status.py
    .\.venv\Scripts\python.exe scripts\jr_status.py --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from job_radar.config import DB_PATH


def collect_status(db_path: Path, followup_days: int = 4) -> dict[str, object]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
        status_counts = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status ORDER BY c DESC").fetchall()
        }
        market_counts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT market, status, COUNT(*) AS count,
                       SUM(CASE WHEN email_source IN ('JD_EXTRACTED','SITE_HR_EXTRACTED','WEB_HR_FOUND','SITE_CONTACT_EXTRACTED')
                                 AND primary_email IS NOT NULL AND primary_email != '' THEN 1 ELSE 0 END) AS verified_email
                FROM jobs
                WHERE status IN ('new', 'shortlisted', 'watch', 'applied')
                GROUP BY market, status
                ORDER BY market, status
                """
            ).fetchall()
        ]
        recent_runs = [
            dict(r)
            for r in conn.execute(
                "SELECT run_date, run_tag, sites, cells_run, raw_scraped, duplicates_skipped, filtered_out, net_new FROM daily_runs ORDER BY id DESC LIMIT 5"
            ).fetchall()
        ] if "daily_runs" in tables else []

        agency_stats = {}
        agency_followups_due = 0
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=followup_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if "agencies" in tables:
            agency_stats = {
                r["status"]: {"count": r["c"], "has_email": r["has_em"]}
                for r in conn.execute(
                    """
                    SELECT status, COUNT(*) c,
                           SUM(CASE WHEN primary_email IS NOT NULL AND primary_email != '' THEN 1 ELSE 0 END) has_em
                    FROM agencies GROUP BY status
                    """
                ).fetchall()
            }
            agency_followups_due = conn.execute(
                """
                SELECT COUNT(*) FROM agencies
                WHERE status = 'pitched'
                  AND primary_email IS NOT NULL AND primary_email != ''
                  AND (outcome IS NULL OR outcome = '')
                  AND (pitched_at IS NOT NULL AND pitched_at != '' AND pitched_at <= ?)
                """,
                (cutoff_iso,),
            ).fetchone()[0]

        job_followups_due = conn.execute(
            """
            SELECT COUNT(*) FROM jobs
            WHERE email_sent = 1
              AND primary_email IS NOT NULL AND primary_email != ''
              AND (outcome IS NULL OR outcome = '')
              AND (email_sent_at IS NOT NULL AND email_sent_at != '' AND email_sent_at <= ?)
            """,
            (cutoff_iso,),
        ).fetchone()[0]

        bounced_count = (
            conn.execute("SELECT COUNT(*) FROM bounced_emails").fetchone()[0]
            if "bounced_emails" in tables
            else 0
        )

        return {
            "db_path": str(db_path),
            "tables": tables,
            "jobs_total": sum(status_counts.values()),
            "jobs_by_status": status_counts,
            "active_by_market": market_counts,
            "agencies_by_status": agency_stats,
            "followups_due": {
                "cutoff_days": followup_days,
                "jobs": job_followups_due,
                "agencies": agency_followups_due,
            },
            "bounced_blocklist": bounced_count,
            "recent_runs": recent_runs,
        }
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Job Radar DB status summary.")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--followup-days", type=int, default=4)
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()

    data = collect_status(args.db, followup_days=args.followup_days)
    if args.json:
        print(json.dumps(data, indent=2))
        return

    print(f"DB: {data['db_path']} | Total jobs: {data['jobs_total']} | Bounced blocklist: {data['bounced_blocklist']}")
    print("Status:", json.dumps(data["jobs_by_status"]))
    print("Agencies:", json.dumps(data["agencies_by_status"]))
    print("Follow-ups due:", json.dumps(data["followups_due"]))
    print("\nActive by market:")
    for row in data["active_by_market"]:  # type: ignore[union-attr]
        print(f"  {row['market']:12s} | {row['status']:11s}: {row['count']:4d} (verified_email={row['verified_email']})")


if __name__ == "__main__":
    main()
