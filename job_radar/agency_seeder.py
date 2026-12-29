"""Verified boutique software agency seed loader + concurrent live HR/careers crawler."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from job_radar.enrichment import (
    _clean_domain,
    _default_session,
    crawl_domain_for_hr_emails,
    resolve_mx_records,
)
from job_radar.storage import JobStore, utc_now_iso

log = logging.getLogger(__name__)

SEED_PATH = Path(__file__).resolve().parent / "data" / "agencies_seed.json"


def _detect_ats_from_links(html: str) -> tuple[str, str, str]:
    """Detect public ATS URLs (Greenhouse, Lever, Ashby, Workable, SmartRecruiters) from careers HTML."""
    soup = BeautifulSoup(html or "", "html.parser")
    patterns = (
        ("greenhouse", "boards.greenhouse.io/"),
        ("greenhouse", "job-boards.greenhouse.io/"),
        ("lever", "jobs.lever.co/"),
        ("ashby", "jobs.ashbyhq.com/"),
        ("workable", "apply.workable.com/"),
        ("smartrecruiters", "jobs.smartrecruiters.com/"),
    )
    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        low = href.lower()
        for ats_name, marker in patterns:
            if marker in low:
                rest = href.split(marker, 1)[1].split("?", 1)[0].strip("/")
                slug = rest.split("/", 1)[0].strip()
                if slug and len(slug) >= 2:
                    return ats_name, slug, href
    return "", "", ""


def _enrich_one_agency(entry: dict[str, Any], timeout: float) -> tuple[dict[str, Any], bool, bool, bool]:
    website = str(entry.get("website") or "").strip()
    domain = _clean_domain(urlparse(website).netloc) if website else ""
    rec = dict(entry)
    rec["domain"] = domain
    verified_live = False
    email_found = False
    ats_detected = False

    if not domain:
        return rec, verified_live, email_found, ats_detected

    sess = _default_session()
    try:
        mx_ok, _ = resolve_mx_records(domain, store=None)
        careers_url = str(rec.get("careers_url") or "")
        try:
            resp = sess.get(careers_url or website, timeout=timeout, allow_redirects=True)
            if resp.status_code == 200 and resp.text:
                verified_live = True
                rec["verified_at"] = utc_now_iso()
                ats_hint, ats_slug, found_url = _detect_ats_from_links(resp.text)
                if ats_hint and not rec.get("ats_hint"):
                    rec["ats_hint"] = ats_hint
                    rec["ats_slug"] = ats_slug
                    rec["careers_url"] = rec.get("careers_url") or found_url
                    ats_detected = True
        except requests.RequestException:
            pass

        if mx_ok:
            # Crawl without touching shared SQLite connection from worker thread.
            all_emails, best_email, _ctx = crawl_domain_for_hr_emails(
                domain, store=None, session=sess, timeout=timeout,
            )
            if best_email:
                rec["primary_email"] = best_email
                rec["all_emails"] = all_emails
                rec["email_source"] = "SITE_HR_EXTRACTED"
                email_found = True
    finally:
        sess.close()
    return rec, verified_live, email_found, ats_detected


def seed_and_enrich_agencies(
    store: JobStore,
    *,
    seed_path: Path = SEED_PATH,
    crawl_live: bool = True,
    timeout: float = 4.0,
    max_workers: int = 8,
) -> dict[str, int]:
    """Load verified agencies JSON into SQLite and concurrently crawl live sites for HR emails/ATS."""
    if not seed_path.exists():
        return {"loaded": 0, "verified_live": 0, "emails_found": 0, "ats_detected": 0}
    items: list[dict[str, Any]] = json.loads(seed_path.read_text(encoding="utf-8"))
    stats = {"loaded": 0, "verified_live": 0, "emails_found": 0, "ats_detected": 0}

    if not crawl_live:
        for entry in items:
            rec = dict(entry)
            rec["domain"] = _clean_domain(urlparse(str(rec.get("website") or "")).netloc)
            store.upsert_agency(rec)
            stats["loaded"] += 1
        return stats

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_enrich_one_agency, entry, timeout) for entry in items]
        for fut in as_completed(futs):
            rec, v_live, e_found, a_det = fut.result()
            store.upsert_agency(rec)
            stats["loaded"] += 1
            if v_live:
                stats["verified_live"] += 1
            if e_found:
                stats["emails_found"] += 1
            if a_det:
                stats["ats_detected"] += 1
    return stats
