"""CLI entrypoint for Job Radar v2 (international remote + agencies + India backup)."""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from datetime import datetime
from pathlib import Path

from job_radar.agency_seeder import seed_and_enrich_agencies
from job_radar.config import (
    ALL_KNOWN_SITES,
    CONNECTOR_SITES,
    DATA_DIR,
    DB_PATH,
    DEFAULT_HOURS_OLD,
    DEFAULT_SITES,
    INTL_API_SITES,
    INTL_INDEED_SITE,
    JD_TRUNCATE_CHARS,
    LINKEDIN_POSTS_SITE,
    LINKEDIN_SITE,
    OUTPUT_DIR,
    RUNS_DIR,
    RunConfig,
)
from job_radar.connectors import fetch_connector_details_for_survivors
from job_radar.enrichment import enrich_contacts, resolve_company_domain_deep
from job_radar.exporter import export_run_outputs
from job_radar.filters import evaluate_job
from job_radar.linkedin_connector import close_linkedin_clients
from job_radar.linkedin_posts_connector import interactive_login_linkedin_posts
from job_radar.models import FilterResult, RawJob
from job_radar.agency_contacts import import_agency_contacts, run_agency_hunt
from job_radar.outreach import (
    build_agency_pitch_draft,
    build_agency_pitch_html,
    build_followup_draft,
    build_followup_html,
    build_linkedin_dm_note,
    get_resume_pdf_path,
    sanitize_cli_subject,
)
from job_radar.reconcile import run_reconciliation
from job_radar.setup_wizard import (
    extract_resume_facts,
    init_profile_from_example,
    run_doctor,
    run_setup_wizard,
)
from job_radar.scraper import fetch_naukri_details_for_survivors, run_scrape
from job_radar.storage import GENERIC_REGION_CITIES, JobStore
from job_radar.web import export_static_dashboard


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="job-radar",
        description="Zero-LLM-token international remote, boutique agency, and India job aggregator.",
    )
    parser.add_argument(
        "--sites",
        nargs="+",
        default=None,
        help=f"Sites to query (default fast v2: {' '.join(DEFAULT_SITES)}; add 'linkedin' or use --with-linkedin)",
    )
    parser.add_argument(
        "--market",
        choices=("all", "intl", "india"),
        default="all",
        help="Target market scope: all (default), intl (remote + strong currency + ATS), or india (backup boards)",
    )
    parser.add_argument(
        "--with-linkedin",
        action="store_true",
        help="Opt into slow public logged-out LinkedIn guest scraping (cookie-free, +25-40m).",
    )
    parser.add_argument(
        "--with-linkedin-posts",
        action="store_true",
        help="Opt into read-only LinkedIn Posts scanning (Home Feed Recent + Content Search, no post cap).",
    )
    parser.add_argument(
        "--login-linkedin-posts",
        action="store_true",
        help="Open a visible Chromium window to log into your LinkedIn account once for --with-linkedin-posts.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run the LinkedIn posts Playwright browser visibly instead of headless.",
    )
    parser.add_argument(
        "--cities",
        nargs="+",
        default=None,
        help="Optional India city codes filter (e.g., REM BLR HYD GUR NOI DEL PUN CHE FAR)",
    )
    parser.add_argument(
        "--queries",
        nargs="+",
        default=None,
        help="Optional query codes filter (e.g., FS FE BE SWE AI FS_SWE FE_BE CORE)",
    )
    parser.add_argument(
        "--hours-old",
        type=int,
        default=DEFAULT_HOURS_OLD,
        help=f"Max posting age in hours (default: {DEFAULT_HOURS_OLD})",
    )
    parser.add_argument(
        "--results-per-cell",
        type=int,
        default=None,
        help="Optional cap override per cell",
    )
    parser.add_argument(
        "--max-cells",
        type=int,
        default=None,
        help="Optional cap on total search cells (smoke runs)",
    )
    parser.add_argument(
        "--min-score",
        type=int,
        default=0,
        help="Optional minimum heuristic_score to include in net_new_jobs.json",
    )
    parser.add_argument("--proxies", nargs="+", default=[], help="Optional proxies")
    parser.add_argument("--skip-mx", action="store_true", help="Skip dnspython MX lookups")
    parser.add_argument("--dry-run", action="store_true", help="Scrape and filter without writing DB or outputs")
    parser.add_argument(
        "--linkedin-transport",
        choices=("guest",),
        default="guest",
        help="Account-safe cookie-free public guest mode ONLY.",
    )
    parser.add_argument(
        "--mark-status",
        nargs=2,
        metavar=("JOB_ID", "STATUS"),
        help="Update a job's status in SQLite",
    )
    parser.add_argument(
        "--resume-dir",
        type=Path,
        default=None,
        help="Resume an interrupted run directory",
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="Sync legacy trackers (seen_jobs.csv, Naukri scratch, Wellfound, Instahyre notes) & purge poisoned caches.",
    )
    parser.add_argument(
        "--seed-agencies",
        action="store_true",
        help="Load verified boutique agency seed list into SQLite & crawl live sites for HR emails/ATS links.",
    )
    parser.add_argument(
        "--no-crawl-agencies",
        action="store_true",
        help="Skip live HTTP crawling when running --seed-agencies.",
    )
    parser.add_argument(
        "--agency-manifest",
        type=Path,
        default=None,
        help="Emit Gmail staging manifest JSON for verified agencies not yet pitched/drafted.",
    )
    parser.add_argument(
        "--followup-manifest",
        type=Path,
        default=None,
        help="Emit Day 4/10 follow-up Gmail manifest JSON (+ LinkedIn DM notes) for unreplied jobs & agencies.",
    )
    parser.add_argument(
        "--followup-days",
        type=int,
        default=4,
        help="Minimum days since send/pitch before emitting a follow-up (default: 4).",
    )
    parser.add_argument(
        "--followup-touch",
        type=int,
        choices=(1, 2),
        default=1,
        help="Follow-up touch number: 1 (Day 4 gentle bump) or 2 (Day 10 close-the-loop).",
    )
    parser.add_argument(
        "--import-agencies",
        type=Path,
        default=None,
        help="Bulk-import newly discovered Tier-1 Western / Tier-2 Bridge agencies JSON into SQLite (deduped by domain/slug).",
    )
    parser.add_argument(
        "--dynamic-discover",
        action="store_true",
        help="Run the full Dynamic Open-Internet Discovery Engine (ATS dorking + agency web discovery + HN/Reddit/funding RSS + dead-link check).",
    )
    parser.add_argument(
        "--discover-ats",
        action="store_true",
        help="Run Dynamic ATS search dorking and poll newly discovered Greenhouse/Lever/Ashby/Workable boards.",
    )
    parser.add_argument(
        "--discover-agencies",
        action="store_true",
        help="Discover new Tier-1 Western & Tier-2 Bridge agencies from the web and auto-mine their ATS boards.",
    )
    parser.add_argument(
        "--discover-open-web",
        action="store_true",
        help="Poll HN Algolia 'Who is Hiring', Reddit [Hiring] feeds, and TechCrunch/EU-Startups funding RSS.",
    )
    parser.add_argument(
        "--check-links",
        action="store_true",
        help="Run lightweight HEAD/GET health checks on shortlisted/watch URLs and auto-reject confirmed 404/410 dead links.",
    )
    parser.add_argument(
        "--massive-discover",
        action="store_true",
        help="Scale agency & remote-company discovery via free keyless global indexes (remoteintech 876+ repo, GitHub orgs, RemoteOK JSON API) and auto-register ATS boards.",
    )
    parser.add_argument(
        "--hunt-agency-contacts",
        action="store_true",
        help="Deep-crawl agency sites (follow careers/team/contact links) for published HR/careers/founder/CTO/general emails, then Apollo waterfall fallback. Updates agencies missing an email.",
    )
    parser.add_argument(
        "--hunt-agency-id",
        type=int,
        action="append",
        default=None,
        help="Restrict --hunt-agency-contacts to this agency id (repeatable).",
    )
    parser.add_argument(
        "--no-waterfall-agencies",
        action="store_true",
        help="Skip Apollo/Hunter/Prospeo waterfall fallback during --hunt-agency-contacts.",
    )
    parser.add_argument(
        "--import-agency-contacts",
        type=Path,
        default=None,
        help="Import LLM web-search verified agency contacts JSON ([{agency_id|slug|name, email, source, contact_name, contact_role, contact_linkedin, evidence_url}]); MX + bounce + domain validated.",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="Rebuild static output/dashboard.html + CSVs without scraping.",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Run the 60-second setup wizard to configure data/profile.json, profile.md, and data/jobs.db.",
    )
    parser.add_argument(
        "--from-json",
        type=Path,
        default=None,
        help="Non-interactive profile JSON override used with --setup (agent-friendly onboarding).",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        default=None,
        help="Resume file (PDF/DOCX/MD/TXT) to extract hints from and copy into data/resumes/ during --setup.",
    )
    parser.add_argument(
        "--init-profile",
        action="store_true",
        help="Create starter data/profile.json, profile.md, and data/resumes/ from profile.example.json.",
    )
    parser.add_argument(
        "--extract-resume",
        type=Path,
        default=None,
        help="Extract structured contact/URL/skill hints and text preview from a PDF/DOCX/MD/TXT resume (JSON output).",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Run a fast health check on Python deps, profile configuration, resume PDFs, and SQLite DB.",
    )
    parser.add_argument(
        "--enrich-contacts",
        action="store_true",
        help="Run Apollo/Hunter/Prospeo waterfall + deliverability gate for shortlisted/watch jobs missing verified emails.",
    )
    parser.add_argument(
        "--max-domains",
        type=int,
        default=25,
        help="Max unique company domains to query per --enrich-contacts run (default: 25).",
    )
    parser.add_argument(
        "--seed-bounces",
        action="store_true",
        help="Seed permanent `bounced_emails` blocklist from historical bounced rows in SQLite.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DB_PATH,
        help=f"SQLite database path (default: {DB_PATH})",
    )
    return parser.parse_args(argv)


def _emit_followup_manifest(
    store: JobStore,
    out_path: Path,
    *,
    days: int = 4,
    touch: int = 1,
) -> dict[str, int]:
    from datetime import timedelta, timezone
    from job_radar.contact_waterfall import is_email_suppressed

    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    body_dir = out_path.parent / "followup_bodies"
    body_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, object]] = []
    seen_emails: set[str] = set()
    job_count = 0
    agency_count = 0

    ag_rows = store.conn.execute(
        """
        SELECT * FROM agencies
        WHERE status = 'pitched'
          AND primary_email IS NOT NULL AND TRIM(primary_email) != ''
          AND (outcome IS NULL OR outcome = '')
          AND pitched_at IS NOT NULL AND pitched_at != '' AND pitched_at <= ?
        ORDER BY pitched_at ASC
        """,
        (cutoff,),
    ).fetchall()
    for r in ag_rows:
        d = dict(r)
        em = str(d.get("primary_email") or "").strip().lower()
        if not em or em in seen_emails or is_email_suppressed(store, em):
            continue
        seen_emails.add(em)
        subj, _ = build_followup_draft(d, is_agency=True, touch=touch)
        bf = body_dir / f"followup_agency_{d['id']}_t{touch}.html"
        bf.write_text(build_followup_html(d, is_agency=True, touch=touch), encoding="utf-8")
        items.append({
            "kind": "agency",
            "agency_id": d["id"],
            "name": d["name"],
            "to": em,
            "subject": subj,
            "body_file": str(bf),
            "linkedin_dm_note": build_linkedin_dm_note(d, is_agency=True),
            "contact_linkedin": d.get("contact_linkedin") or "",
            "touch": touch,
        })
        agency_count += 1

    job_rows = store.conn.execute(
        """
        SELECT * FROM jobs
        WHERE email_sent = 1
          AND primary_email IS NOT NULL AND TRIM(primary_email) != ''
          AND (outcome IS NULL OR outcome = '')
          AND email_sent_at IS NOT NULL AND email_sent_at != '' AND email_sent_at <= ?
          AND (company_type IS NULL OR company_type != 'mnc')
        ORDER BY CASE market WHEN 'intl_remote' THEN 0 WHEN 'agency' THEN 1 ELSE 2 END, email_sent_at ASC
        """,
        (cutoff,),
    ).fetchall()
    for r in job_rows:
        d = dict(r)
        em = str(d.get("primary_email") or "").strip().lower()
        if not em or em in seen_emails or is_email_suppressed(store, em):
            continue
        seen_emails.add(em)
        subj, _ = build_followup_draft(d, is_agency=False, touch=touch)
        bf = body_dir / f"followup_job_{d['id']}_t{touch}.html"
        bf.write_text(build_followup_html(d, is_agency=False, touch=touch), encoding="utf-8")
        items.append({
            "kind": "job",
            "id": d["id"],
            "company": d["company"],
            "title": d["title"],
            "market": d.get("market") or "india_backup",
            "to": em,
            "subject": subj,
            "body_file": str(bf),
            "linkedin_dm_note": build_linkedin_dm_note(d, is_agency=False),
            "touch": touch,
        })
        job_count += 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"touch": touch, "cutoff_days": days, "items": items}, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"total": len(items), "agencies": agency_count, "jobs": job_count}


def _import_new_agencies(store: JobStore, entries: list[dict[str, object]]) -> dict[str, int]:
    from urllib.parse import urlparse
    from job_radar.enrichment import _clean_domain

    existing_domains = {
        (r[0] or "").strip().lower()
        for r in store.conn.execute("SELECT domain FROM agencies WHERE domain IS NOT NULL AND domain != ''").fetchall()
    }
    stats = {"received": len(entries), "inserted": 0, "skipped_dupe": 0, "skipped_invalid": 0}
    for raw in entries:
        if not isinstance(raw, dict):
            stats["skipped_invalid"] += 1
            continue
        name = str(raw.get("name") or "").strip()
        website = str(raw.get("website") or "").strip()
        if not name or not website:
            stats["skipped_invalid"] += 1
            continue
        dom = _clean_domain(urlparse(website).netloc or website)
        if not dom or "." not in dom:
            stats["skipped_invalid"] += 1
            continue
        if dom in existing_domains:
            stats["skipped_dupe"] += 1
            continue
        rec = dict(raw)
        rec["domain"] = dom
        store.upsert_agency(rec)
        existing_domains.add(dom)
        stats["inserted"] += 1
    return stats


def _emit_agency_manifest(store: JobStore, out_path: Path) -> int:
    rows = store.conn.execute(
        """
        SELECT * FROM agencies
        WHERE status = 'to_pitch'
          AND primary_email != ''
          AND email_source IN ('SITE_HR_EXTRACTED', 'JD_EXTRACTED', 'WEB_HR_FOUND', 'SITE_CONTACT_EXTRACTED')
          AND (gmail_draft_id = '' OR gmail_draft_id IS NULL)
        ORDER BY region_currency, name
        """
    ).fetchall()
    body_dir = out_path.parent / "agency_bodies"
    body_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = get_resume_pdf_path("FullStack")
    items = []
    for r in rows:
        d = dict(r)
        subj, _body = build_agency_pitch_draft(d)
        bf = body_dir / f"agency_{d['id']}.html"
        bf.write_text(build_agency_pitch_html(d), encoding="utf-8")
        items.append({
            "agency_id": d["id"],
            "name": d["name"],
            "to": d["primary_email"],
            "email_source": d["email_source"],
            "subject": sanitize_cli_subject(subj).replace("'", ""),
            "body_file": str(bf),
            "resume_pdf": str(pdf_path),
        })
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"items": items}, indent=2, ensure_ascii=False), encoding="utf-8")
    return len(items)


def run_pipeline(args: argparse.Namespace) -> dict[str, object]:
    if args.doctor:
        res = run_doctor()
        print(json.dumps(res, indent=2))
        return res

    if args.extract_resume:
        res = extract_resume_facts(args.extract_resume)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return res

    if args.init_profile:
        res = init_profile_from_example()
        print(json.dumps(res, indent=2))
        return res

    if args.setup:
        res = run_setup_wizard(
            from_json=args.from_json,
            resume_path=args.resume,
            non_interactive=bool(args.from_json),
        )
        print(json.dumps(res, indent=2))
        return res

    if args.login_linkedin_posts:
        ok = interactive_login_linkedin_posts()
        return {"login_linkedin_posts": ok}

    if args.reconcile:
        rec_stats = run_reconciliation(args.db)
        print("Reconciliation summary:", json.dumps(rec_stats, indent=2))
        if not args.seed_agencies and not args.agency_manifest and not args.export_only and not args.sites:
            dash = export_static_dashboard(args.db)
            print(f"Dashboard rebuilt: {dash}")
            return {"reconcile": rec_stats, "dashboard": str(dash)}

    store = JobStore(args.db)
    try:
        if args.seed_agencies:
            ag_stats = seed_and_enrich_agencies(store, crawl_live=not args.no_crawl_agencies)
            print("Agency seeding summary:", json.dumps(ag_stats, indent=2))
            if not args.agency_manifest and not args.export_only and not args.sites:
                dash = export_static_dashboard(args.db)
                print(f"Dashboard rebuilt: {dash}")
                return {"agencies": ag_stats, "dashboard": str(dash)}

        if args.import_agency_contacts:
            entries = json.loads(args.import_agency_contacts.read_text(encoding="utf-8"))
            if isinstance(entries, dict):
                entries = entries.get("items") or entries.get("contacts") or []
            imp_stats = import_agency_contacts(store, entries)
            print("Agency contact import summary:", json.dumps(imp_stats, indent=2))
            if not args.agency_manifest and not args.export_only and not args.sites:
                dash = export_static_dashboard(args.db)
                print(f"Dashboard rebuilt: {dash}")
                return {"agency_import": imp_stats, "dashboard": str(dash)}

        if args.hunt_agency_contacts:
            hunt_stats = run_agency_hunt(
                store,
                agency_ids=args.hunt_agency_id,
                use_waterfall=not args.no_waterfall_agencies,
            )
            print("Agency hunt summary:", json.dumps(hunt_stats, indent=2))
            if not args.agency_manifest and not args.export_only and not args.sites:
                dash = export_static_dashboard(args.db)
                print(f"Dashboard rebuilt: {dash}")
                return {"agency_hunt": hunt_stats, "dashboard": str(dash)}

        if args.dynamic_discover or args.discover_ats or args.discover_agencies or args.discover_open_web or args.check_links or args.massive_discover:
            from job_radar.agency_discovery import run_agency_discovery
            from job_radar.dynamic_ats import run_dynamic_ats_discovery
            from job_radar.health_and_rank import check_shortlisted_links
            from job_radar.massive_discovery import run_massive_discovery
            from job_radar.open_web_discovery import run_open_web_discovery, save_funding_signals

            dyn_summary: dict[str, object] = {}
            collected_raw: list[RawJob] = []

            if args.dynamic_discover or args.massive_discover:
                rok_jobs, massive_stats = run_massive_discovery(
                    store,
                    max_remoteintech=150,
                    include_remoteok=True,
                    include_github_orgs=True,
                    boards_path=DATA_DIR / "discovered_ats_boards.json",
                )
                collected_raw.extend(rok_jobs)
                dyn_summary["massive_discovery"] = massive_stats
                print("Massive discovery summary:", json.dumps(massive_stats, indent=2), flush=True)

            if args.dynamic_discover or args.discover_ats:
                ats_jobs, ats_stats = run_dynamic_ats_discovery(
                    boards_path=DATA_DIR / "discovered_ats_boards.json",
                    dork=True,
                    max_poll=30,
                )
                collected_raw.extend(ats_jobs)
                dyn_summary["dynamic_ats"] = ats_stats
                print("Dynamic ATS summary:", json.dumps(ats_stats, indent=2), flush=True)

            if args.dynamic_discover or args.discover_agencies:
                ag_disc_stats = run_agency_discovery(store, max_new=30, mine_ats=True)
                dyn_summary["agency_discovery"] = ag_disc_stats
                print("Agency discovery summary:", json.dumps(ag_disc_stats, indent=2), flush=True)

            if args.dynamic_discover or args.discover_open_web:
                ow_jobs, funding_signals, ow_stats = run_open_web_discovery(max_hn_comments=200, timeout=8.0)
                collected_raw.extend(ow_jobs)
                funding_path = save_funding_signals(funding_signals, OUTPUT_DIR / "funding_signals.json")
                ow_stats["funding_signals_path"] = str(funding_path)
                dyn_summary["open_web"] = ow_stats
                print("Open-web discovery summary:", json.dumps(ow_stats, indent=2), flush=True)

            if collected_raw and not args.dry_run:
                dyn_inserted = 0
                dyn_dupes = 0
                dyn_filtered = 0
                dyn_seen: set[str] = set()
                for job in collected_raw:
                    if job.board_job_id in dyn_seen or job.dedupe_key in dyn_seen:
                        dyn_dupes += 1
                        continue
                    dyn_seen.add(job.board_job_id)
                    dyn_seen.add(job.dedupe_key)
                    if store.is_known(job.board_job_id, job.dedupe_key) is not None:
                        dyn_dupes += 1
                        continue
                    filt = evaluate_job(job, max_desc_chars=JD_TRUNCATE_CHARS, max_age_days=35)
                    if not filt.passed:
                        dyn_filtered += 1
                        store.insert_job(job, filt)
                        continue
                    contact = enrich_contacts(job, store=store, mem_cache={}, skip_mx=args.skip_mx, crawl_site=False)
                    store.insert_job(job, filt, contact)
                    dyn_inserted += 1
                dyn_summary["jobs_ingested"] = {
                    "raw_collected": len(collected_raw),
                    "dupes_skipped": dyn_dupes,
                    "filtered_out": dyn_filtered,
                    "net_new_inserted": dyn_inserted,
                }
                print("Dynamic jobs ingested:", json.dumps(dyn_summary["jobs_ingested"], indent=2), flush=True)

            if args.dynamic_discover or args.check_links:
                health_stats = check_shortlisted_links(store, limit=120, max_workers=8, dry_run=args.dry_run)
                dyn_summary["link_health"] = health_stats
                print("Link health summary:", json.dumps(health_stats, indent=2), flush=True)

            if not args.dry_run and not args.sites:
                dash = export_static_dashboard(args.db)
                dyn_summary["dashboard"] = str(dash)
                print(f"Dashboard rebuilt: {dash}", flush=True)
            if not args.sites:
                return dyn_summary

        if args.import_agencies:
            raw_payload = json.loads(args.import_agencies.read_text(encoding="utf-8"))
            if isinstance(raw_payload, dict):
                raw_payload = raw_payload.get("items") or raw_payload.get("agencies") or []
            imp_ag_stats = _import_new_agencies(store, raw_payload)
            print("New agencies import summary:", json.dumps(imp_ag_stats, indent=2))
            if not args.hunt_agency_contacts and not args.agency_manifest and not args.export_only and not args.sites:
                dash = export_static_dashboard(args.db)
                print(f"Dashboard rebuilt: {dash}")
                return {"agencies_imported": imp_ag_stats, "dashboard": str(dash)}

        if args.agency_manifest:
            n_items = _emit_agency_manifest(store, args.agency_manifest)
            print(f"Agency Gmail manifest emitted: {args.agency_manifest} ({n_items} verified agencies)")
            if not args.followup_manifest and not args.export_only and not args.sites:
                return {"agency_manifest_count": n_items}

        if args.followup_manifest:
            fu_stats = _emit_followup_manifest(
                store,
                args.followup_manifest,
                days=args.followup_days,
                touch=args.followup_touch,
            )
            print(f"Follow-up manifest emitted: {args.followup_manifest} ({json.dumps(fu_stats)})")
            if not args.export_only and not args.sites:
                return {"followup_manifest": fu_stats}

        if args.seed_bounces or args.enrich_contacts:
            from job_radar.contact_waterfall import run_waterfall_for_shortlisted, seed_bounced_emails_from_jobs

            if args.seed_bounces and not args.enrich_contacts:
                n_seeded = seed_bounced_emails_from_jobs(store)
                print(f"Seeded {n_seeded} historical bounced email(s) into permanent blocklist.")
                return {"bounces_seeded": n_seeded}
            wf_stats = run_waterfall_for_shortlisted(store, max_domains=args.max_domains)
            print("Contact waterfall summary:", json.dumps(wf_stats, indent=2))
            if not args.export_only and not args.sites:
                dash = export_static_dashboard(args.db)
                print(f"Dashboard rebuilt: {dash}")
                return {"waterfall": wf_stats, "dashboard": str(dash)}

        if args.export_only:
            seen_n = store.export_csv(DATA_DIR / "seen_jobs.csv")
            active_n = store.export_csv(DATA_DIR / "active_jobs.csv", statuses=("new", "shortlisted", "watch"))
            dash = export_static_dashboard(args.db)
            print(f"Exported: dashboard={dash}, seen={seen_n}, active={active_n}")
            return {"dashboard": str(dash), "seen": seen_n, "active": active_n}

        if args.mark_status:
            ident, new_status = args.mark_status
            updated = store.update_status(ident, new_status)
            print(f"Updated {updated} row(s) matching '{ident}' -> '{new_status}'.")
            return {"updated": updated}

        date_tag = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        if args.resume_dir:
            run_dir = Path(args.resume_dir).expanduser().resolve()
            if not run_dir.exists():
                raise SystemExit(f"Resume run directory not found: {run_dir}")
            out_dir = OUTPUT_DIR / run_dir.name
        else:
            run_dir = RUNS_DIR / date_tag
            out_dir = OUTPUT_DIR / date_tag

        # Resolve sites list
        if args.sites:
            sites = tuple(s.lower() for s in args.sites)
        else:
            sites = DEFAULT_SITES
            if args.with_linkedin:
                sites = (*sites, LINKEDIN_SITE)
            if args.with_linkedin_posts:
                sites = (*sites, LINKEDIN_POSTS_SITE)
        if args.with_linkedin and LINKEDIN_SITE not in sites:
            sites = (*sites, LINKEDIN_SITE)
        if args.with_linkedin_posts and LINKEDIN_POSTS_SITE not in sites:
            sites = (*sites, LINKEDIN_POSTS_SITE)

        config = RunConfig(
            sites=sites,
            location_codes=tuple(c.upper() for c in args.cities) if args.cities else None,
            query_codes=tuple(q.upper() for q in args.queries) if args.queries else None,
            hours_old=args.hours_old,
            results_per_cell=args.results_per_cell,
            proxies=tuple(args.proxies),
            skip_mx=args.skip_mx,
            dry_run=args.dry_run,
            max_cells=args.max_cells,
            linkedin_transport="guest",
            market_scope=args.market,
            include_linkedin=args.with_linkedin,
            include_linkedin_posts=args.with_linkedin_posts,
            linkedin_posts_headed=args.headed,
        )

        raw_jobs, cell_stats = run_scrape(config, run_dir / "raw_checkpoint.jsonl", db_path=args.db)

        seen_in_run: set[str] = set()
        seen_in_run_prefixes: dict[str, set[str]] = {}
        reject_counts: Counter[str] = Counter()
        email_source_counts: Counter[str] = Counter()
        market_counts: Counter[str] = Counter()
        mx_mem_cache: dict[str, tuple[bool, list[str]]] = {}
        stage1_survivors: list[tuple[RawJob, FilterResult]] = []
        known_dupes = 0
        in_run_dupes = 0
        india_max_age = max(21, (config.hours_old + 23) // 24)
        intl_max_age = max(30, (config.hours_old + 23) // 24)

        for job in raw_jobs:
            prefix, _, city = job.dedupe_key.rpartition("|")
            seen_cities = seen_in_run_prefixes.get(prefix, set())
            is_state_alias_dupe = bool(seen_cities) and (
                city in GENERIC_REGION_CITIES or bool(seen_cities & GENERIC_REGION_CITIES)
            )
            if job.board_job_id in seen_in_run or job.dedupe_key in seen_in_run or is_state_alias_dupe:
                in_run_dupes += 1
                continue
            seen_in_run.add(job.board_job_id)
            seen_in_run.add(job.dedupe_key)
            seen_in_run_prefixes.setdefault(prefix, set()).add(city)

            existing = store.is_known(job.board_job_id, job.dedupe_key)
            if existing is not None:
                known_dupes += 1
                if not config.dry_run:
                    store.touch_existing(int(existing["id"]))
                continue

            # Enforce market-aware freshness on Stage 1 (30d intl/agency, 21d India backup)
            eff_age = intl_max_age if (job.market or "") in ("intl_remote", "agency") else india_max_age
            filt = evaluate_job(job, max_desc_chars=JD_TRUNCATE_CHARS, max_age_days=eff_age)
            if not filt.passed:
                reject_counts[filt.reject_reason or "REJECT_UNKNOWN"] += 1
                if not config.dry_run:
                    store.insert_job(job, filt)
                continue

            stage1_survivors.append((job, filt))

        # Stage 2: fetch full descriptions only for surviving two-stage India boards/connectors
        survivor_jobs = [job for job, _ in stage1_survivors]
        naukri_details_fetched = fetch_naukri_details_for_survivors(survivor_jobs, config)
        connector_details_fetched = fetch_connector_details_for_survivors(survivor_jobs, config)
        stage2_total = naukri_details_fetched + sum(connector_details_fetched.values())

        net_new_records: list[dict[str, object]] = []
        below_min_score = 0
        two_stage_sites = {"naukri", *CONNECTOR_SITES}

        for job, filt in stage1_survivors:
            if job.site in two_stage_sites and (job.description or job.date_posted):
                eff_age = intl_max_age if (job.market or "") in ("intl_remote", "agency") else india_max_age
                filt = evaluate_job(job, max_desc_chars=JD_TRUNCATE_CHARS, max_age_days=eff_age)
                if not filt.passed:
                    reject_counts[filt.reject_reason or "REJECT_UNKNOWN"] += 1
                    if not config.dry_run:
                        store.insert_job(job, filt)
                    continue

            if not config.dry_run and not config.skip_mx:
                contact_preview = enrich_contacts(job, store=store, mem_cache=mx_mem_cache, skip_mx=True)
                if not contact_preview.company_domain and not contact_preview.all_emails:
                    deep_dom = resolve_company_domain_deep(
                        job.company,
                        wellfound_company_url=job.company_url,
                        job_url_direct=job.job_url_direct,
                        store=store,
                        mem_cache=mx_mem_cache,
                    )
                    if deep_dom:
                        job.company_url_direct = f"https://{deep_dom}"

            contact = enrich_contacts(
                job,
                store=None if config.dry_run else store,
                mem_cache=mx_mem_cache,
                skip_mx=config.skip_mx,
                crawl_site=not config.dry_run and not config.skip_mx,
            )

            row_id = 0 if config.dry_run else store.insert_job(job, filt, contact)
            if filt.heuristic_score < args.min_score:
                below_min_score += 1
                continue

            email_source_counts[contact.email_source] += 1
            market_counts[filt.market] += 1
            net_new_records.append(
                {
                    "id": row_id,
                    "board_job_id": job.board_job_id,
                    "site": job.site,
                    "market": filt.market,
                    "company_type": filt.company_type,
                    "work_eligibility": filt.work_eligibility,
                    "visa_contract_type": filt.visa_contract_type,
                    "timezone_req": filt.timezone_req,
                    "country": filt.country,
                    "currency": filt.currency,
                    "salary_max_usd": filt.salary_max_usd,
                    "title": job.title,
                    "company": job.company,
                    "location": job.location,
                    "is_remote": job.is_remote,
                    "date_posted": job.date_posted,
                    "role_track": job.role_track,
                    "search_pool": job.search_pool,
                    "experience_range": job.experience_range,
                    "skills": job.skills,
                    "heuristic_score": filt.heuristic_score,
                    "matched_keywords": filt.matched_keywords,
                    "negative_signals": filt.negative_signals,
                    "exp_years_min": filt.exp_years_min,
                    "exp_years_max": filt.exp_years_max,
                    "exp_snippet": filt.exp_snippet,
                    "salary_text": job.salary_text,
                    "primary_email": contact.primary_email,
                    "all_emails": contact.all_emails,
                    "email_source": contact.email_source,
                    "email_verified_status": contact.email_verified_status,
                    "company_domain": contact.company_domain,
                    "mx_valid": contact.mx_valid,
                    "job_url": job.job_url,
                    "job_url_direct": job.job_url_direct,
                    "description": filt.clean_description,
                }
            )

        run_stats = {
            "sites": list(config.sites),
            "market_scope": config.market_scope,
            "cells_run": len(cell_stats),
            "raw_scraped": len(raw_jobs),
            "in_run_duplicates": in_run_dupes,
            "known_db_duplicates": known_dupes,
            "stage1_survivors": len(stage1_survivors),
            "naukri_details_fetched": naukri_details_fetched,
            "connector_details_fetched": connector_details_fetched,
            "stage2_details_fetched": stage2_total,
            "rejected_total": sum(reject_counts.values()),
            "reject_breakdown": dict(reject_counts),
            "below_min_score": below_min_score,
            "net_new_count": len(net_new_records),
            "market_counts": dict(market_counts),
            "email_sources": dict(email_source_counts),
        }

        outputs: dict[str, Path] = {}
        if not config.dry_run:
            store.record_daily_run(
                run_tag=date_tag,
                sites=list(config.sites),
                cells_run=len(cell_stats),
                raw_scraped=len(raw_jobs),
                duplicates_skipped=in_run_dupes + known_dupes,
                filtered_out=sum(reject_counts.values()),
                net_new=len(net_new_records),
            )
            outputs = export_run_outputs(out_dir, net_new_records, run_stats)
            outputs["dashboard"] = export_static_dashboard(args.db)
            store.export_csv(DATA_DIR / "seen_jobs.csv")
            store.export_csv(DATA_DIR / "active_jobs.csv", statuses=("new", "shortlisted", "watch"))

        print("\n=== JOB-RADAR v2 SUMMARY (0 LLM TOKENS) ===")
        print(f"Market scope       : {config.market_scope} (with_linkedin={config.include_linkedin})")
        print(f"Cells scraped      : {run_stats['cells_run']}")
        print(f"Raw listings       : {run_stats['raw_scraped']}")
        print(f"Duplicates skipped : {in_run_dupes + known_dupes} (in-run: {in_run_dupes}, DB: {known_dupes})")
        print(f"Stage-2 JDs fetched: {stage2_total} (naukri={naukri_details_fetched}, {connector_details_fetched})")
        print(f"Filtered out       : {run_stats['rejected_total']} {dict(reject_counts)}")
        print(f"Net-new survivors  : {len(net_new_records)} | markets={dict(market_counts)} | emails={dict(email_source_counts)}")
        if outputs:
            print(f"LLM JSON packet    : {outputs['json']}")
            print(f"Summary CSV        : {outputs['csv']}")
            print(f"Dashboard HTML     : {outputs['dashboard']}")
            print(f"SQLite tracker     : {args.db}")
        return {"run_stats": run_stats, "outputs": {k: str(v) for k, v in outputs.items()}}
    finally:
        store.close()
        close_linkedin_clients()


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    args = parse_args(argv)
    run_pipeline(args)


if __name__ == "__main__":
    main()
