"""Local web dashboard server (hardened WAL API) and single-file portable HTML exporter."""

from __future__ import annotations

import argparse
import json
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from job_radar.config import BRIDGE_PLATFORMS, DB_PATH, OUTPUT_DIR
from job_radar.outreach import (
    build_agency_pitch_draft,
    get_answers_bank,
    get_candidate_identity,
    get_resume_pdf_path,
    normalize_resume_track,
    prepare_draft_payload,
)
from job_radar.storage import JobStore

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "dashboard.html"
MAX_BODY_BYTES = 256 * 1024
ALLOWED_JOB_STATUSES = {"new", "shortlisted", "watch", "applied", "skipped", "rejected"}
ALLOWED_OUTCOMES = {"", "replied", "interview", "bounced", "rejected_after_apply", "offer"}
ALLOWED_AGENCY_STATUSES = {"to_pitch", "pitched", "replied", "interview", "skip"}


def _compact_jd(text: str, static: bool) -> str:
    s = (text or "").strip()
    if static and len(s) > 1200:
        return s[:1200].rstrip() + "\n…[truncated in static view — open live server or job link for full JD]"
    return s


def load_dashboard_state(db_path: Path = DB_PATH, *, static: bool = False) -> dict[str, Any]:
    store = JobStore(db_path)
    try:
        run_rows = store.conn.execute(
            "SELECT * FROM daily_runs ORDER BY run_date DESC, id DESC LIMIT 40"
        ).fetchall()
        runs = [
            {
                "id": r["id"],
                "run_tag": r["run_tag"],
                "run_date": r["run_date"],
                "sites": json.loads(r["sites"] or "[]"),
                "cells_run": r["cells_run"],
                "raw_scraped": r["raw_scraped"],
                "duplicates_skipped": r["duplicates_skipped"],
                "filtered_out": r["filtered_out"],
                "net_new": r["net_new"],
            }
            for r in run_rows
        ]

        # Aggregate exact per-day extracted & finalized totals (excluding legacy_source imports)
        day_runs_rows = store.conn.execute(
            """
            SELECT run_date,
                   COUNT(*) AS sweeps,
                   COALESCE(SUM(raw_scraped), 0) AS raw_scraped,
                   COALESCE(SUM(duplicates_skipped), 0) AS duplicates_skipped,
                   COALESCE(SUM(filtered_out), 0) AS filtered_out,
                   COALESCE(SUM(net_new), 0) AS net_new
            FROM daily_runs
            WHERE run_date IS NOT NULL AND run_date != ''
            GROUP BY run_date
            """
        ).fetchall()
        day_jobs_rows = store.conn.execute(
            """
            SELECT run_date,
                   SUM(CASE WHEN COALESCE(legacy_source,'')='' AND (status='shortlisted' OR (status='applied' AND verdict='APPLY')) THEN 1 ELSE 0 END) AS apply_count,
                   SUM(CASE WHEN COALESCE(legacy_source,'')='' AND (status='watch' OR (status='applied' AND verdict='WATCH')) THEN 1 ELSE 0 END) AS watch_count,
                   SUM(CASE WHEN COALESCE(legacy_source,'')='' AND status='applied' AND COALESCE(verdict,'') NOT IN ('APPLY','WATCH') THEN 1 ELSE 0 END) AS applied_other,
                   SUM(CASE WHEN COALESCE(legacy_source,'')='' AND status='new' THEN 1 ELSE 0 END) AS pending_new,
                   SUM(CASE WHEN COALESCE(legacy_source,'')='' AND status='rejected' AND COALESCE(reject_reason,'') LIKE 'LLM_DISCARDED:%' THEN 1 ELSE 0 END) AS discarded_llm,
                   SUM(CASE WHEN COALESCE(legacy_source,'')!='' THEN 1 ELSE 0 END) AS legacy_imported
            FROM jobs
            WHERE run_date IS NOT NULL AND run_date != ''
            GROUP BY run_date
            """
        ).fetchall()
        by_day: dict[str, dict[str, Any]] = {}
        for r in day_runs_rows:
            rd = r["run_date"]
            by_day[rd] = {
                "run_date": rd,
                "sweeps": int(r["sweeps"] or 0),
                "raw_scraped": int(r["raw_scraped"] or 0),
                "duplicates_skipped": int(r["duplicates_skipped"] or 0),
                "filtered_out": int(r["filtered_out"] or 0),
                "net_new": int(r["net_new"] or 0),
                "apply_count": 0,
                "watch_count": 0,
                "finalized_total": 0,
                "pending_new": 0,
                "discarded_llm": 0,
                "legacy_imported": 0,
            }
        for r in day_jobs_rows:
            rd = r["run_date"]
            rec = by_day.setdefault(
                rd,
                {
                    "run_date": rd,
                    "sweeps": 0,
                    "raw_scraped": 0,
                    "duplicates_skipped": 0,
                    "filtered_out": 0,
                    "net_new": 0,
                    "apply_count": 0,
                    "watch_count": 0,
                    "finalized_total": 0,
                    "pending_new": 0,
                    "discarded_llm": 0,
                    "legacy_imported": 0,
                },
            )
            apply_c = int(r["apply_count"] or 0)
            watch_c = int(r["watch_count"] or 0)
            other_c = int(r["applied_other"] or 0)
            rec["apply_count"] = apply_c
            rec["watch_count"] = watch_c
            rec["finalized_total"] = apply_c + watch_c + other_c
            rec["pending_new"] = int(r["pending_new"] or 0)
            rec["discarded_llm"] = int(r["discarded_llm"] or 0)
            rec["legacy_imported"] = int(r["legacy_imported"] or 0)
        daily_summary = sorted(by_day.values(), key=lambda x: x["run_date"], reverse=True)[:30]

        job_rows = store.conn.execute(
            """
            SELECT id, board_job_id, site, title, company, location, is_remote,
                   date_posted, salary_text, role_track, description, heuristic_score,
                   primary_email, email_source, email_verified_status, mx_valid, contact_context,
                   job_url, job_url_direct, status, run_date, llm_score, verdict, resume_variant,
                   why_fits, reject_reason, blocker_tag, email_subject, email_body, email_sent,
                   email_sent_at, notes, applied_at, gmail_draft_id, gmail_draft_url,
                   draft_staged_at, followup_at, resume_pdf, outcome, outcome_at,
                   market, company_type, country, currency, salary_min_usd, salary_max_usd,
                   work_eligibility, visa_contract_type, timezone_req, legacy_source
            FROM jobs
            WHERE status IN ('shortlisted', 'applied', 'watch')
            ORDER BY
                CASE market
                    WHEN 'intl_remote' THEN 3
                    WHEN 'agency' THEN 3
                    ELSE 1
                END DESC,
                CASE
                    WHEN email_source IN ('JD_EXTRACTED', 'SITE_HR_EXTRACTED', 'WEB_HR_FOUND') THEN 2
                    WHEN primary_email != '' THEN 1
                    ELSE 0
                END DESC,
                COALESCE(llm_score, heuristic_score) DESC,
                id DESC
            """
        ).fetchall()
        jobs = []
        for r in job_rows:
            norm_track = normalize_resume_track(r["resume_variant"] or "", r["title"] or "", r["role_track"] or "")
            pdf_name = r["resume_pdf"] or get_resume_pdf_path(norm_track).name
            jobs.append(
                {
                    "id": r["id"],
                    "board_job_id": r["board_job_id"],
                    "site": r["site"],
                    "title": r["title"],
                    "company": r["company"],
                    "location": r["location"],
                    "is_remote": bool(r["is_remote"]),
                    "date_posted": r["date_posted"] or "",
                    "salary_text": r["salary_text"] or "",
                    "salary_min_usd": r["salary_min_usd"],
                    "salary_max_usd": r["salary_max_usd"],
                    "currency": r["currency"] or "",
                    "country": r["country"] or "",
                    "market": r["market"] or "india_backup",
                    "company_type": r["company_type"] or "unknown",
                    "work_eligibility": r["work_eligibility"] or "",
                    "visa_contract_type": r["visa_contract_type"] or "",
                    "timezone_req": r["timezone_req"] or "",
                    "legacy_source": r["legacy_source"] or "",
                    "role_track": r["role_track"] or "",
                    "description": _compact_jd(r["description"] or "", static=static),
                    "heuristic_score": r["heuristic_score"] or 0,
                    "primary_email": r["primary_email"] or "",
                    "email_source": r["email_source"] or "NONE",
                    "email_verified_status": r["email_verified_status"] or "none",
                    "mx_valid": bool(r["mx_valid"]),
                    "contact_context": r["contact_context"] or "",
                    "job_url": r["job_url"] or "",
                    "job_url_direct": r["job_url_direct"] or "",
                    "status": r["status"],
                    "run_date": r["run_date"] or "",
                    "llm_score": r["llm_score"],
                    "verdict": r["verdict"] or "",
                    "resume_variant": norm_track,
                    "resume_pdf": pdf_name,
                    "why_fits": r["why_fits"] or "",
                    "reject_reason": r["reject_reason"] or "",
                    "blocker_tag": r["blocker_tag"] or "",
                    "email_subject": r["email_subject"] or "",
                    "email_body": r["email_body"] or "",
                    "email_sent": bool(r["email_sent"]),
                    "email_sent_at": r["email_sent_at"] or "",
                    "notes": r["notes"] or "",
                    "applied_at": r["applied_at"] or "",
                    "gmail_draft_id": r["gmail_draft_id"] or "",
                    "gmail_draft_url": r["gmail_draft_url"] or "",
                    "draft_staged_at": r["draft_staged_at"] or "",
                    "followup_at": r["followup_at"] or "",
                    "outcome": r["outcome"] or "",
                    "outcome_at": r["outcome_at"] or "",
                }
            )

        ag_rows = store.conn.execute(
            "SELECT * FROM agencies ORDER BY CASE WHEN primary_email != '' THEN 1 ELSE 0 END DESC, region_currency, name"
        ).fetchall()
        agencies = []
        for a in ag_rows:
            d = dict(a)
            subj, body = build_agency_pitch_draft(d)
            agencies.append(
                {
                    "id": d["id"],
                    "name": d["name"],
                    "website": d["website"],
                    "domain": d["domain"],
                    "country": d["country"],
                    "city": d["city"],
                    "region_currency": d["region_currency"],
                    "size_band": d["size_band"],
                    "stack_tags": json.loads(d["stack_tags"] or "[]"),
                    "careers_url": d["careers_url"],
                    "ats_hint": d["ats_hint"],
                    "ats_slug": d["ats_slug"],
                    "primary_email": d["primary_email"],
                    "email_source": d["email_source"],
                    "contact_name": d["contact_name"],
                    "contact_role": d["contact_role"],
                    "contact_linkedin": d.get("contact_linkedin") or "",
                    "why_good_fit": d["why_good_fit"],
                    "pitch_subject": d["pitch_subject"] or subj,
                    "pitch_body": d["pitch_body"] or body,
                    "gmail_draft_id": d.get("gmail_draft_id") or "",
                    "gmail_draft_url": d["gmail_draft_url"],
                    "status": d["status"],
                    "followup_at": d["followup_at"],
                    "pitched_at": d["pitched_at"],
                    "outcome": d["outcome"],
                    "notes": d["notes"],
                    "verified_at": d["verified_at"],
                }
            )

        return {
            "runs": runs,
            "daily_summary": daily_summary,
            "jobs": jobs,
            "agencies": agencies,
            "bridges": list(BRIDGE_PLATFORMS),
            "answers_bank": get_answers_bank(),
            "candidate": get_candidate_identity(),
        }
    finally:
        store.close()


def render_dashboard_html(db_path: Path = DB_PATH, static: bool = False) -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    state_json = json.dumps(load_dashboard_state(db_path, static=static), ensure_ascii=False).replace("</", "<\\/")
    return (
        template.replace("__IS_STATIC__", "true" if static else "false")
        .replace("__INITIAL_STATE__", state_json)
    )


def export_static_dashboard(db_path: Path = DB_PATH, out_path: Path | None = None) -> Path:
    target = out_path or (OUTPUT_DIR / "dashboard.html")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_dashboard_html(db_path, static=True), encoding="utf-8")
    return target


def _is_same_origin(origin: str, host_header: str) -> bool:
    if not origin:
        return True  # Non-browser CLI/curl requests omit Origin
    parsed = urlparse(origin)
    return parsed.netloc == host_header or parsed.hostname in ("127.0.0.1", "localhost")


def make_handler(db_path: Path) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: object) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> tuple[dict[str, Any] | None, str | None]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None, "Invalid Content-Length"
            if length < 0 or length > MAX_BODY_BYTES:
                return None, f"Body too large (max {MAX_BODY_BYTES} bytes)"
            if length == 0:
                return {}, None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(data, dict):
                    return None, "JSON body must be an object"
                return data, None
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return None, str(exc)

        def _check_origin(self) -> bool:
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if not _is_same_origin(origin, host):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin request blocked"})
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path == "/":
                html = render_dashboard_html(db_path, static=False).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(html)
                return
            if path == "/api/state":
                self._send_json(HTTPStatus.OK, load_dashboard_state(db_path, static=False))
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_PATCH(self) -> None:  # noqa: N802
            if not self._check_origin():
                return
            path = urlparse(self.path).path
            m_job = re.fullmatch(r"/api/jobs/(\d+)", path)
            m_ag = re.fullmatch(r"/api/agencies/(\d+)", path)
            if not m_job and not m_ag:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return

            body, err = self._read_json_body()
            if err or body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": err or "Bad request"})
                return

            store = JobStore(db_path)
            try:
                if m_job:
                    job_id = int(m_job.group(1))
                    status = body.get("status")
                    if status is not None and status not in ALLOWED_JOB_STATUSES:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid status: {status}"})
                        return
                    outcome = body.get("outcome")
                    if outcome is not None and outcome not in ALLOWED_OUTCOMES:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid outcome: {outcome}"})
                        return
                    email_sent = body.get("email_sent")
                    if email_sent is not None and not isinstance(email_sent, bool):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "email_sent must be boolean"})
                        return
                    store.update_tracking(
                        job_id,
                        status=status,
                        email_sent=email_sent,
                        notes=str(body["notes"]) if "notes" in body and body["notes"] is not None else None,
                        followup_at=str(body["followup_at"]) if "followup_at" in body and body["followup_at"] is not None else None,
                        outcome=outcome,
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "id": job_id})
                    return

                agency_id = int(m_ag.group(1))  # type: ignore[union-attr]
                status = body.get("status")
                if status is not None and status not in ALLOWED_AGENCY_STATUSES:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid agency status: {status}"})
                    return
                store.update_agency(
                    agency_id,
                    status=status,
                    notes=str(body["notes"]) if "notes" in body and body["notes"] is not None else None,
                    followup_at=str(body["followup_at"]) if "followup_at" in body and body["followup_at"] is not None else None,
                    outcome=str(body["outcome"]) if "outcome" in body and body["outcome"] is not None else None,
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "id": agency_id})
            finally:
                store.close()

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_origin():
                return
            path = urlparse(self.path).path
            m_draft = re.fullmatch(r"/api/jobs/(\d+)/draft-payload", path)
            m_old = re.fullmatch(r"/api/jobs/(\d+)/stage-draft", path)
            if not m_draft and not m_old:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            job_id = int((m_draft or m_old).group(1))  # type: ignore[union-attr]
            store = JobStore(db_path)
            try:
                res = prepare_draft_payload(job_id, store)
            finally:
                store.close()
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST, res)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    return DashboardHandler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Job Radar v2 Tracking Web Dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--export-only", action="store_true", help="Write static output/dashboard.html and exit")
    args = parser.parse_args(argv)

    static_path = export_static_dashboard(args.db)
    print(f"Static dashboard exported: {static_path} ({static_path.stat().st_size:,} bytes)")
    if args.export_only:
        return

    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.db))
    print(f"Job Radar v2 Dashboard live at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
