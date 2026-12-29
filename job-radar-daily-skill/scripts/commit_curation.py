"""Commit batched LLM curation decisions, refresh exports, and emit Gmail staging manifest (v2)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import os

ROOT = Path(os.environ["JOB_RADAR_ROOT"]).expanduser() if os.environ.get("JOB_RADAR_ROOT") else Path(__file__).resolve().parents[2]
if not (ROOT / "job_radar").exists():
    ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

from job_radar.config import DATA_DIR, DB_PATH, OUTPUT_DIR
from job_radar.enrichment import _is_ignored_email, is_valid_email_syntax, resolve_mx_records
from job_radar.outreach import (
    RESUMES_DIR,
    VERIFIED_EMAIL_SOURCES,
    build_clean_email_draft,
    build_clean_email_html,
    build_gmail_draft_url,
    default_followup_date,
    get_resume_pdf_path,
    normalize_resume_track,
    sanitize_cli_subject,
)
from job_radar.storage import JobStore, utc_now_iso
from job_radar.web import export_static_dashboard


def _is_malformed_email(email: str) -> bool:
    return not is_valid_email_syntax(email) or _is_ignored_email(email)


def _queue_manifest_item(row: dict, track: str, email: str, email_src: str, subj: str, body_dir: Path) -> dict[str, object]:
    pdf_path = get_resume_pdf_path(track)
    body_dir.mkdir(parents=True, exist_ok=True)
    bf = body_dir / f"body_{row['id']}.html"
    temp_row_html = dict(row)
    temp_row_html["resume_variant"] = track
    bf.write_text(build_clean_email_html(temp_row_html), encoding="utf-8")
    return {
        "id": row["id"],
        "to": email,
        "email_source": email_src,
        "company": row["company"],
        "title": row["title"],
        "market": row.get("market") or "india_backup",
        "subject": sanitize_cli_subject(subj).replace("'", ""),
        "body_file": str(bf),
        "resume_pdf": str(pdf_path if pdf_path.exists() else (RESUMES_DIR / pdf_path.name)),
    }


def _export_outputs(store: JobStore, db_path: Path) -> tuple[int, int, Path]:
    seen_n = store.export_csv(DATA_DIR / "seen_jobs.csv")
    active_n = store.export_csv(DATA_DIR / "active_jobs.csv", statuses=("new", "shortlisted", "watch"))
    dash = export_static_dashboard(db_path)
    return seen_n, active_n, dash


def record_staged_drafts(draft_map_path: Path, db_path: Path, *, agency_mode: bool = False) -> None:
    payload = json.loads(draft_map_path.read_text(encoding="utf-8"))
    store = JobStore(db_path)
    try:
        now = utc_now_iso()
        fu = default_followup_date(5 if agency_mode else 4)
        updated = 0
        for raw_id, draft_info in payload.items():
            rec_id = int(raw_id)
            if isinstance(draft_info, dict):
                did = str(draft_info.get("id") or "").strip()
                tid = str(draft_info.get("threadId") or "").strip()
                mid = str(draft_info.get("messageId") or "").strip()
                durl = str(draft_info.get("url") or build_gmail_draft_url(did, thread_id_hex=tid, message_id_hex=mid)).strip()
            else:
                did = str(draft_info).strip()
                durl = build_gmail_draft_url(did)
            if not did:
                continue
            if agency_mode:
                store.update_agency(rec_id, gmail_draft_id=did, gmail_draft_url=durl, followup_at=fu)
            else:
                store.update_tracking(rec_id, gmail_draft_id=did, gmail_draft_url=durl, draft_staged_at=now, followup_at=fu)
            updated += 1
        seen_n, active_n, dash = _export_outputs(store, db_path)
        print(f"Recorded {updated} draft(s) (agency_mode={agency_mode}); rebuilt {dash} (seen={seen_n}, active={active_n})")
    finally:
        store.close()


def upgrade_contacts(contacts_path: Path, manifest_out: Path | None, db_path: Path) -> None:
    items = json.loads(contacts_path.read_text(encoding="utf-8"))
    store = JobStore(db_path)
    try:
        manifest_items: list[dict[str, object]] = []
        body_dir = contacts_path.parent / "gmail_bodies"
        upgraded = 0
        for entry in items:
            jid = int(entry["id"])
            email = str(entry.get("email") or "").strip().lower()
            src = str(entry.get("source") or "WEB_HR_FOUND").strip()
            ctx = str(entry.get("context") or "Verified via targeted web search").strip()
            if _is_malformed_email(email) or src not in VERIFIED_EMAIL_SOURCES:
                print(f"Skipping invalid contact for job {jid}: {email} ({src})")
                continue
            domain = email.split("@", 1)[1]
            mx_ok, _ = resolve_mx_records(domain, store=store)
            if not mx_ok:
                print(f"Skipping unverified MX contact for job {jid}: {email} (MX=False)")
                continue
            row_db = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,)).fetchone()
            if row_db is None:
                continue
            row = dict(row_db)
            track = normalize_resume_track(row.get("resume_variant") or "", row["title"], row.get("role_track") or "")
            temp_row = dict(row)
            temp_row["resume_variant"] = track
            temp_row["primary_email"] = email
            temp_row["email_source"] = src
            temp_row["contact_context"] = ctx
            subj, body = build_clean_email_draft(temp_row)
            store.conn.execute(
                """
                UPDATE jobs
                SET primary_email = ?, all_emails = ?, email_source = ?, email_verified_status = 'verified',
                    contact_context = ?, mx_valid = 1, email_subject = ?, email_body = ?
                WHERE id = ?
                """,
                (email, json.dumps([email]), src, ctx, subj, body, jid),
            )
            upgraded += 1
            if not (row.get("gmail_draft_id") or "").strip():
                manifest_items.append(_queue_manifest_item(temp_row, track, email, src, subj, body_dir))

        store.conn.commit()
        if manifest_out is not None:
            manifest_out.parent.mkdir(parents=True, exist_ok=True)
            manifest_out.write_text(json.dumps({"items": manifest_items}, indent=2, ensure_ascii=False), encoding="utf-8")
        seen_n, active_n, dash = _export_outputs(store, db_path)
        print(f"Upgraded {upgraded} verified HR contact(s); manifest={len(manifest_items)}; rebuilt {dash} (seen={seen_n}, active={active_n})")
    finally:
        store.close()


def commit_curation(decisions_path: Path, manifest_out: Path | None, db_path: Path) -> None:
    data = json.loads(decisions_path.read_text(encoding="utf-8"))
    apply_items = data.get("apply") or []
    watch_items = data.get("watch") or []
    discard_items = data.get("discard") or []

    apply_map = {int(x["id"]): x for x in apply_items}
    watch_map = {int(x["id"]): x for x in watch_items}
    discard_map = {int(x["id"]): str(x.get("reason") or "LLM_DISCARDED: Role mismatch") for x in discard_items}

    if (set(apply_map) & set(discard_map)) or (set(apply_map) & set(watch_map)) or (set(watch_map) & set(discard_map)):
        raise ValueError("Overlapping IDs across apply / watch / discard!")

    store = JobStore(db_path)
    try:
        rows = store.conn.execute("SELECT * FROM jobs WHERE status = 'new' ORDER BY id").fetchall()
        db_ids = {r["id"] for r in rows}
        all_given = set(apply_map) | set(watch_map) | set(discard_map)
        if db_ids != all_given:
            raise ValueError(
                f"Decision IDs do not match status='new' rows! missing={sorted(db_ids - all_given)}, extra={sorted(all_given - db_ids)}"
            )

        by_id = {r["id"]: dict(r) for r in rows}
        shortlisted_summary = []
        manifest_items = []
        queued_emails: set[str] = set()
        body_dir = decisions_path.parent / "gmail_bodies"

        for verdict, mapping in (("APPLY", apply_map), ("WATCH", watch_map)):
            for jid, item in mapping.items():
                row = by_id[jid]
                score = int(item.get("score", row.get("heuristic_score") or 75))
                track = normalize_resume_track(str(item.get("track") or ""), row["title"], row.get("role_track") or "")
                ctype = str(item.get("company_type") or "").strip() or None
                pdf_path = get_resume_pdf_path(track)
                why = str(item.get("why_fits") or "").strip()

                email = (row.get("primary_email") or "").strip()
                email_src = (row.get("email_source") or "NONE").strip()
                if email and _is_malformed_email(email):
                    store.conn.execute(
                        "UPDATE jobs SET primary_email='', all_emails='[]', email_source='NONE', email_verified_status='none', contact_context='' WHERE id=?",
                        (jid,),
                    )
                    email = ""
                    email_src = "NONE"

                subj, body = ("", "")
                if email and email_src in VERIFIED_EMAIL_SOURCES:
                    temp_row = dict(row)
                    temp_row["resume_variant"] = track
                    subj, body = build_clean_email_draft(temp_row)

                store.apply_curation(
                    job_id=jid, verdict=verdict, llm_score=score, resume_variant=track,
                    why_fits=why, blocker_tag=str(item.get("blocker") or ""),
                    email_subject=subj, email_body=body, company_type=ctype,
                )
                store.update_tracking(jid, resume_pdf=pdf_path.name)
                shortlisted_summary.append((verdict, score, jid, track, pdf_path.name, row, why, email, email_src))

                # Stage drafts for ALL verified APPLY and WATCH rows (deduped by recipient email).
                norm_em = email.lower()
                if email and email_src in VERIFIED_EMAIL_SOURCES and not (row.get("gmail_draft_id") or "").strip() and norm_em not in queued_emails:
                    existing_sent_or_draft = store.conn.execute(
                        "SELECT id FROM jobs WHERE LOWER(primary_email)=? AND ((gmail_draft_id IS NOT NULL AND gmail_draft_id!='') OR email_sent=1) LIMIT 1",
                        (norm_em,),
                    ).fetchone()
                    if existing_sent_or_draft is None:
                        item_entry = _queue_manifest_item(row, track, email, email_src, subj, body_dir)
                        item_entry["verdict"] = verdict
                        manifest_items.append(item_entry)
                        queued_emails.add(norm_em)

        for jid, reason in discard_map.items():
            clean_reason = reason if reason.startswith("LLM_DISCARDED:") else f"LLM_DISCARDED: {reason}"
            store.conn.execute(
                "UPDATE jobs SET status='rejected', verdict='REJECT', reject_reason=? WHERE id=?",
                (clean_reason, jid),
            )
        store.conn.commit()

        # Consistent path under output/<run_tag>/shortlist_and_drafts.md
        run_tag = str(data.get("run_tag") or utc_now_iso()[:10]).strip()
        out_dir = OUTPUT_DIR / run_tag
        out_dir.mkdir(parents=True, exist_ok=True)
        md_lines = [
            f"# Curated Shortlist & Outreach ({run_tag})",
            "",
            f"- **APPLY shortlisted:** {len(apply_map)}",
            f"- **WATCH secondary:** {len(watch_map)}",
            f"- **Discarded by LLM:** {len(discard_map)}",
            f"- **Verified Gmail drafts ready:** {len(manifest_items)}",
            "",
            "| Verdict | Score | Market | ID | Site | Resume PDF | Company | Title | Location | Email | Why It Fits |",
            "|---|---:|---|---:|---|---|---|---|---|---|---|",
        ]
        for verdict, sc, jid, track, pdf_name, row, why, email, email_src in sorted(shortlisted_summary, key=lambda x: (0 if x[0] == "APPLY" else 1, -x[1], x[2])):
            url = (row.get("job_url_direct") or row["job_url"]).replace("|", "/")
            comp = row["company"].replace("|", "/")
            tit = row["title"].replace("|", "/")
            loc = (row["location"] or "Global").replace("|", "/")
            mkt = (row.get("market") or "india_backup").replace("|", "/")
            em_disp = email if email_src in VERIFIED_EMAIL_SOURCES else "—"
            md_lines.append(f"| {verdict} | {sc} | {mkt} | {jid} | {row['site']} | {pdf_name} | {comp} | [{tit}]({url}) | {loc} | {em_disp} | {why.replace('|', '/')} |")

        shortlist_md = out_dir / "shortlist_and_drafts.md"
        shortlist_md.write_text("\n".join(md_lines), encoding="utf-8")

        if manifest_out is not None:
            manifest_out.parent.mkdir(parents=True, exist_ok=True)
            manifest_out.write_text(json.dumps({"items": manifest_items}, indent=2, ensure_ascii=False), encoding="utf-8")

        seen_n, active_n, dash = _export_outputs(store, db_path)
        print(f"Committed: apply={len(apply_map)}, watch={len(watch_map)}, discarded={len(discard_map)}, gmail_manifest={len(manifest_items)}")
        print(f"Exports: seen_jobs.csv={seen_n}, active_jobs.csv={active_n}, dashboard={dash}, md={shortlist_md}")
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Commit daily curation decisions and record staged Gmail drafts.")
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--decisions", type=Path, default=None)
    parser.add_argument("--upgrade-contacts", type=Path, default=None)
    parser.add_argument("--manifest-out", type=Path, default=None)
    parser.add_argument("--record-drafts", type=Path, default=None)
    parser.add_argument("--agency-drafts", action="store_true", help="Record staged draft IDs against the `agencies` table.")
    args = parser.parse_args()

    if args.record_drafts:
        record_staged_drafts(args.record_drafts, args.db, agency_mode=args.agency_drafts)
        return
    if args.upgrade_contacts:
        upgrade_contacts(args.upgrade_contacts, args.manifest_out, args.db)
        return
    if args.decisions:
        commit_curation(args.decisions, args.manifest_out, args.db)
        return
    parser.error("Provide --decisions, --upgrade-contacts, or --record-drafts")


if __name__ == "__main__":
    main()
