"""Export all `status='new'` rows into compact LLM-readable chunks plus active collision checks (v2)."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

import os

ROOT = Path(os.environ["JOB_RADAR_ROOT"]).expanduser() if os.environ.get("JOB_RADAR_ROOT") else Path(__file__).resolve().parents[2]
if not (ROOT / "job_radar").exists():
    ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

from job_radar.config import DB_PATH
from job_radar.storage import build_dedupe_key, normalize_company


def main() -> None:
    parser = argparse.ArgumentParser(description="Export pending `status='new'` jobs for batched LLM curation.")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--chunk-size", type=int, default=28)
    parser.add_argument("--desc-chars", type=int, default=1400)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for old in args.out_dir.glob("new_chunk_*.json"):
        old.unlink()

    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row
    try:
        new_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, site, market, company_type, work_eligibility, visa_contract_type,
                       timezone_req, country, currency, salary_max_usd, title, company, location,
                       is_remote, date_posted, salary_text, exp_years_min, exp_years_max,
                       matched_keywords, primary_email, email_source, contact_context,
                       job_url, job_url_direct, description, run_date
                FROM jobs
                WHERE status = 'new'
                ORDER BY CASE market WHEN 'intl_remote' THEN 0 WHEN 'agency' THEN 1 ELSE 2 END, id ASC
                """
            ).fetchall()
        ]
        active_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, site, title, company, location, is_remote, status FROM jobs WHERE status IN ('shortlisted', 'watch', 'applied')"
            ).fetchall()
        ]
    finally:
        conn.close()

    print(f"Pending count: {len(new_rows)}")

    active_by_comp: dict[str, list[dict]] = {}
    active_by_key: dict[str, dict] = {}
    for a in active_rows:
        nc = normalize_company(a["company"])
        active_by_comp.setdefault(nc, []).append(a)
        dk = build_dedupe_key(a["title"], a["company"], a["location"], bool(a["is_remote"]))
        active_by_key[dk] = a

    exact_dupes_vs_active = []
    company_overlaps_vs_active = []
    intra_batch_by_comp: dict[str, list[dict]] = {}

    for r in new_rows:
        nc = normalize_company(r["company"])
        dk = build_dedupe_key(r["title"], r["company"], r["location"], bool(r["is_remote"]))
        intra_batch_by_comp.setdefault(nc, []).append(
            {"id": r["id"], "site": r["site"], "market": r["market"], "title": r["title"], "location": r["location"], "salary_text": r["salary_text"]}
        )
        if dk in active_by_key:
            a = active_by_key[dk]
            exact_dupes_vs_active.append({"new_id": r["id"], "active_id": a["id"], "company": r["company"], "title": r["title"]})
        elif nc in active_by_comp:
            for a in active_by_comp[nc]:
                company_overlaps_vs_active.append(
                    {
                        "new_id": r["id"], "new_site": r["site"], "new_title": r["title"],
                        "company": r["company"], "active_id": a["id"], "active_site": a["site"],
                        "active_status": a["status"], "active_title": a["title"],
                    }
                )

    collisions = {
        "exact_dupes_vs_active": exact_dupes_vs_active,
        "company_overlaps_vs_active": company_overlaps_vs_active,
        "intra_batch_multi_company": {k: v for k, v in intra_batch_by_comp.items() if len(v) > 1},
    }
    (args.out_dir / "collisions.json").write_text(json.dumps(collisions, indent=2, ensure_ascii=False), encoding="utf-8")

    total_chunks = 0
    for idx in range(0, len(new_rows), max(1, args.chunk_size)):
        chunk_idx = (idx // max(1, args.chunk_size)) + 1
        chunk = []
        for r in new_rows[idx : idx + args.chunk_size]:
            desc = re.sub(r"\s+", " ", (r["description"] or "").strip())[: args.desc_chars]
            chunk.append(
                {
                    "id": r["id"],
                    "site": r["site"],
                    "market": r["market"] or "india_backup",
                    "company_type": r["company_type"] or "unknown",
                    "work_eligibility": r["work_eligibility"] or "",
                    "visa_contract_type": r["visa_contract_type"] or "",
                    "timezone_req": r["timezone_req"] or "",
                    "country": r["country"] or "",
                    "currency": r["currency"] or "",
                    "salary_max_usd": r["salary_max_usd"],
                    "title": r["title"],
                    "company": r["company"],
                    "location": r["location"],
                    "is_remote": r["is_remote"],
                    "date_posted": r["date_posted"] or "",
                    "salary_text": r["salary_text"] or "",
                    "exp_years_min": r["exp_years_min"],
                    "exp_years_max": r["exp_years_max"],
                    "matched_keywords": json.loads(r["matched_keywords"] or "[]"),
                    "primary_email": r["primary_email"] or "",
                    "email_source": r["email_source"] or "NONE",
                    "contact_context": r["contact_context"] or "",
                    "job_url": r["job_url"] or "",
                    "job_url_direct": r["job_url_direct"] or "",
                    "desc_snippet": desc,
                }
            )
        p = args.out_dir / f"new_chunk_{chunk_idx:02d}.json"
        p.write_text(json.dumps(chunk, indent=2, ensure_ascii=False), encoding="utf-8")
        total_chunks += 1

    print(f"Exported {total_chunks} chunk(s) and collisions.json to {args.out_dir}")


if __name__ == "__main__":
    main()
