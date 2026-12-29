"""Export compact net-new JSON packet, CSV summary, and LLM batch prompt (v2)."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from job_radar.storage import utc_now_iso


def export_run_outputs(
    out_dir: Path,
    net_new_records: list[dict[str, Any]],
    run_stats: dict[str, Any],
) -> dict[str, Path]:
    """Write net_new_jobs.json, net_new_summary.csv, and llm_batch_prompt.md."""
    out_dir.mkdir(parents=True, exist_ok=True)

    sorted_records = sorted(
        net_new_records,
        key=lambda r: (
            1 if r.get("market") in ("intl_remote", "agency") else 0,
            1 if r.get("email_source") in ("JD_EXTRACTED", "SITE_HR_EXTRACTED", "WEB_HR_FOUND") else 0,
            int(r.get("heuristic_score") or 0),
        ),
        reverse=True,
    )

    json_path = out_dir / "net_new_jobs.json"
    payload = {
        "generated_at": utc_now_iso(),
        "run_stats": run_stats,
        "count": len(sorted_records),
        "jobs": sorted_records,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = out_dir / "net_new_summary.csv"
    fieldnames = [
        "id", "board_job_id", "site", "market", "company_type", "work_eligibility",
        "title", "company", "location", "country", "is_remote",
        "date_posted", "role_track", "heuristic_score", "salary_text", "currency",
        "salary_max_usd", "primary_email", "email_source", "mx_valid",
        "job_url", "job_url_direct",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for rec in sorted_records:
            writer.writerow({k: rec.get(k, "") for k in fieldnames})

    prompt_path = out_dir / "llm_batch_prompt.md"
    prompt_text = f"""# Single Batched LLM Pass Prompt (Job Radar v2)

Read `profile.md` and `{json_path}` in one pass.
Review **ALL** {len(sorted_records)} net-new jobs in `net_new_jobs.json`:

1. Score each job (0-100) against `profile.md` (role keywords, core skills, YOE window, excluded stacks, and salary floor configured in `data/profile.json`).
2. Classify verdict: `APPLY` (shortlisted), `WATCH` (good fit with 1 blocker / relocation visa-unspecified), or `REJECT` (hidden mismatch / spam / wrong stack).
3. Tag `company_type` (`startup` | `agency` | `mnc` | `unknown`).
4. Commit via `commit_curation.py` -> writes `{out_dir / "shortlist_and_drafts.md"}` and rebuilds `output/dashboard.html`.
5. Stage **unsent Gmail drafts ONLY** for verified contacts (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`) via bare `gmail mutate create-draft`.
"""
    prompt_path.write_text(prompt_text, encoding="utf-8")

    return {"json": json_path, "csv": csv_path, "prompt": prompt_path}
