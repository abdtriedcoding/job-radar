"""Unit tests for the Job Radar audit upgrades."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from job_radar.cli import _emit_followup_manifest, _import_new_agencies
from job_radar.config import LINKEDIN_POSTS_QUERIES
from job_radar.contact_waterfall import extract_root_domain, find_verified_hr_contact
from job_radar.outreach import (
    PORTFOLIO_URL,
    build_agency_pitch_draft,
    build_clean_email_draft,
    build_followup_draft,
    build_linkedin_dm_note,
)
from job_radar.storage import JobStore


class AuditUpgradesTests(unittest.TestCase):
    def test_extract_root_domain_strips_hiring_subdomains(self) -> None:
        self.assertEqual(extract_root_domain("workat.learntube.ai"), "learntube.ai")
        self.assertEqual(extract_root_domain("careers.thalesgroup.com"), "thalesgroup.com")
        self.assertEqual(extract_root_domain("jobs.acme.co.uk"), "acme.co.uk")
        self.assertEqual(extract_root_domain("team.studio.net.in"), "studio.net.in")
        self.assertEqual(extract_root_domain("www.example.com"), "example.com")

    def test_find_verified_hr_contact_skips_enterprise_mnc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "test.db")
            try:
                res = find_verified_hr_contact("careers.infosys.com", store)
                self.assertEqual(res.freshness_note, "enterprise_mnc_skip")
                self.assertFalse(res.is_verified_deliverable)
            finally:
                store.close()

    def test_personal_hook_and_single_portfolio_url(self) -> None:
        subj, body = build_clean_email_draft({
            "title": "Full-Stack Engineer",
            "company": "Acme Studio",
            "market": "intl_remote",
            "resume_variant": "FullStack",
            "personal_hook": "saw you recently launched a Next.js + Supabase billing product",
        })
        self.assertIn("Acme Studio", subj + body)
        self.assertIn("recently launched a Next.js + Supabase billing product", body)
        from job_radar.outreach import get_portfolio_url
        self.assertIn(get_portfolio_url(), body)
        self.assertEqual(body.count("http"), 1)
        self.assertIn("attached my resume", body.lower())

        _, ag_body = build_agency_pitch_draft({"name": "Northstar Dev", "contact_name": "Alex Rivera"})
        self.assertIn("Hi Alex,", ag_body)
        self.assertEqual(ag_body.count("http"), 1)

    def test_followup_and_linkedin_dm(self) -> None:
        subj, body = build_followup_draft(
            {"name": "Northstar Dev", "contact_name": "Alex Rivera", "pitch_subject": "Quick intro - Candidate"},
            is_agency=True,
            touch=1,
        )
        self.assertTrue(subj.startswith("Re: "))
        self.assertIn("Hi Alex,", body)
        self.assertEqual(body.count("http"), 1)

        note = build_linkedin_dm_note({"name": "Northstar Dev", "contact_name": "Alex Rivera"}, is_agency=True)
        self.assertLessEqual(len(note), 280)
        self.assertIn("Alex", note)

    def test_followup_manifest_and_import_agencies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = JobStore(tmp_path / "test.db")
            try:
                old_ts = (datetime.now(timezone.utc) - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
                imp = _import_new_agencies(store, [
                    {
                        "name": "Pixel Forge",
                        "website": "https://pixelforge.dev",
                        "country": "UK",
                        "region_currency": "GBP",
                        "primary_email": "careers@pixelforge.dev",
                        "email_source": "SITE_HR_EXTRACTED",
                        "status": "pitched",
                    },
                    {
                        "name": "Pixel Forge Duplicate",
                        "website": "https://www.pixelforge.dev",
                        "country": "UK",
                    },
                ])
                self.assertEqual(imp["inserted"], 1)
                self.assertEqual(imp["skipped_dupe"], 1)
                store.conn.execute(
                    "UPDATE agencies SET status = 'pitched', pitched_at = ? WHERE domain = 'pixelforge.dev'",
                    (old_ts,),
                )
                store.conn.commit()

                out_manifest = tmp_path / "followup.json"
                stats = _emit_followup_manifest(store, out_manifest, days=4, touch=1)
                self.assertEqual(stats["agencies"], 1)
                payload = json.loads(out_manifest.read_text(encoding="utf-8"))
                self.assertEqual(len(payload["items"]), 1)
                self.assertTrue(Path(payload["items"][0]["body_file"]).exists())
            finally:
                store.close()

    def test_linkedin_posts_be_query_rebalanced(self) -> None:
        codes = {q["code"] for q in LINKEDIN_POSTS_QUERIES}
        self.assertIn("BE", codes)
        self.assertIn("BE_TS", codes)

    def test_scroll_and_collect_stops_on_known_high_water_mark(self) -> None:
        from job_radar.linkedin_posts_connector import _scroll_and_collect

        fake_cards = [
            {"urn": f"urn:li:activity:{7100000000000000000 + i}", "url": "", "text": "We are hiring", "age_text": "1h"}
            for i in range(6)
        ]

        class _FakePage:
            url = "https://www.linkedin.com/feed/"
            def evaluate(self, js: str):
                if "activity" in js or "listitem" in js:
                    return fake_cards if "innerText" in js else False
                return False

        known = {f"lipost:{7100000000000000000 + i}" for i in range(6)}
        cards = _scroll_and_collect(
            _FakePage(),
            label="TEST",
            max_age_days=7.0,
            known_ids=known,
            known_streak_limit=5,
            jitter=(0.0, 0.0),
        )
        self.assertEqual(len(cards), 6)


if __name__ == "__main__":
    unittest.main()
