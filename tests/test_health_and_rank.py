"""Unit tests for Live Link Health Checker & Dynamic Priority Ranker."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from job_radar.health_and_rank import (
    check_shortlisted_links,
    check_url_health,
    compute_priority_score,
    rank_opportunities,
)
from job_radar.models import FilterResult, RawJob
from job_radar.storage import JobStore


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()


def _mock_response(status_code: int, body: bytes = b"") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.iter_content.return_value = [body[i : i + 1024] for i in range(0, len(body), 1024)] if body else []
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def _insert_sample_job(store: JobStore, idx: int, url: str, status: str = "shortlisted") -> int:
    job = RawJob(
        site="indeed",
        board_job_id=f"indeed:test{idx}",
        title=f"Full Stack Engineer {idx}",
        company=f"Startup {idx}",
        location="Remote",
        is_remote=True,
        date_posted=_iso_days_ago(1),
        job_url=url,
        job_url_direct="",
        company_url="",
        company_url_direct="",
        description="React and Node.js role.",
        salary_text="",
        emails_from_board=[],
        search_pool="INTL-REMOTE",
        role_track="FullStack",
        dedupe_key=f"full stack engineer {idx}|startup {idx}|remote",
    )
    filt = FilterResult(passed=True, heuristic_score=80, market="intl_remote")
    return store.insert_job(job, filt, status_override=status)


class TestPriorityRanker(unittest.TestCase):
    def test_ordering_intl_over_india_over_mnc(self) -> None:
        intl = {
            "title": "Senior Frontend Engineer",
            "market": "intl_remote",
            "email_source": "WEB_HR_FOUND",
            "date_posted": _iso_days_ago(1),
            "llm_score": 85,
            "company_type": "startup",
        }
        india = {
            "title": "Frontend Engineer",
            "market": "india_backup",
            "email_source": "SITE_HR_EXTRACTED",
            "date_posted": _iso_days_ago(1),
            "llm_score": 85,
            "company_type": "startup",
        }
        mnc = {
            "title": "Software Engineer",
            "market": "intl_remote",
            "email_source": "JD_EXTRACTED",
            "date_posted": _iso_days_ago(1),
            "llm_score": 85,
            "company_type": "mnc",
        }

        self.assertGreater(compute_priority_score(intl), compute_priority_score(india))
        self.assertGreater(compute_priority_score(india), compute_priority_score(mnc))

        ranked = rank_opportunities([mnc, india, intl])
        self.assertEqual(
            [r["title"] for r in ranked],
            ["Senior Frontend Engineer", "Frontend Engineer", "Software Engineer"],
        )
        for item in ranked:
            self.assertIn("priority_score", item)
            self.assertIsInstance(item["priority_score"], float)

    def test_score_components(self) -> None:
        # agency (95) + SITE_CONTACT_EXTRACTED (20) + <=7 days (15) + 0.3*50 (15) = 145.0
        row = {
            "market": "agency",
            "email_source": "SITE_CONTACT_EXTRACTED",
            "date_posted": _iso_days_ago(5),
            "llm_score": 50,
            "company_type": "agency",
        }
        self.assertEqual(compute_priority_score(row), 145.0)

        # tier1_direct_intl (100) + portal-only (0) + <=14 days (5) + 0.3*40 (12) = 117.0
        row2 = {
            "market": "tier1_direct_intl",
            "email_source": "NONE",
            "date_posted": _iso_days_ago(10),
            "llm_score": 40,
            "company_type": "product",
        }
        self.assertEqual(compute_priority_score(row2), 117.0)

    def test_heuristic_fallback_when_llm_score_missing(self) -> None:
        row = {
            "market": "india_backup",
            "email_source": "NONE",
            "date_posted": _iso_days_ago(30),
            "llm_score": None,
            "heuristic_score": 60,
        }
        # 40 + 0 + 0 + 0.3*60 = 58.0
        self.assertEqual(compute_priority_score(row), 58.0)


class TestLinkHealthChecker(unittest.TestCase):
    @patch("job_radar.health_and_rank.requests.head")
    def test_head_200_alive(self, mock_head: MagicMock) -> None:
        mock_head.return_value = _mock_response(200)
        self.assertEqual(check_url_health("https://example.com/job/1"), ("alive", 200))

    @patch("job_radar.health_and_rank.requests.head")
    def test_head_404_and_410_dead(self, mock_head: MagicMock) -> None:
        mock_head.return_value = _mock_response(404)
        self.assertEqual(check_url_health("https://example.com/job/missing"), ("dead", 404))
        mock_head.return_value = _mock_response(410)
        self.assertEqual(check_url_health("https://example.com/job/gone"), ("dead", 410))

    @patch("job_radar.health_and_rank.requests.get")
    @patch("job_radar.health_and_rank.requests.head")
    def test_403_and_429_and_timeout_unknown(self, mock_head: MagicMock, mock_get: MagicMock) -> None:
        mock_head.return_value = _mock_response(403)
        mock_get.return_value = _mock_response(403)
        self.assertEqual(check_url_health("https://example.com/job/waf"), ("unknown", 403))

        mock_head.return_value = _mock_response(429)
        self.assertEqual(check_url_health("https://example.com/job/ratelimited"), ("unknown", 429))

        mock_head.side_effect = requests.Timeout("timed out")
        self.assertEqual(check_url_health("https://example.com/job/slow"), ("unknown", 0))

    @patch("job_radar.health_and_rank.requests.get")
    @patch("job_radar.health_and_rank.requests.head")
    def test_405_fallback_to_get_alive_and_expired_text(
        self, mock_head: MagicMock, mock_get: MagicMock
    ) -> None:
        mock_head.return_value = _mock_response(405)
        mock_get.return_value = _mock_response(200, b"<html><body>Apply now!</body></html>")
        self.assertEqual(check_url_health("https://example.com/job/open"), ("alive", 200))
        mock_get.assert_called_once()

        mock_get.reset_mock()
        mock_get.return_value = _mock_response(
            200, b"<html><body>Sorry, this job is no longer available.</body></html>"
        )
        self.assertEqual(check_url_health("https://example.com/job/expired"), ("dead", 200))

        mock_get.return_value = _mock_response(
            200, b"<html><body>This position has been filled.</body></html>"
        )
        self.assertEqual(check_url_health("https://example.com/job/filled"), ("dead", 200))

    def test_invalid_url_unknown(self) -> None:
        self.assertEqual(check_url_health(""), ("unknown", 0))
        self.assertEqual(check_url_health("not-a-url"), ("unknown", 0))


class TestCheckShortlistedLinks(unittest.TestCase):
    @patch("job_radar.health_and_rank.check_url_health")
    def test_marks_only_dead_never_unknown(self, mock_check: MagicMock) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "jobs.db"
            store = JobStore(db_path)
            try:
                id_alive = _insert_sample_job(store, 1, "https://example.com/alive", status="shortlisted")
                id_dead = _insert_sample_job(store, 2, "https://example.com/dead", status="shortlisted")
                id_unknown = _insert_sample_job(store, 3, "https://example.com/unknown", status="watch")
                id_new = _insert_sample_job(store, 4, "https://example.com/new-dead", status="new")

                def fake_health(url: str, timeout: float = 4.0) -> tuple[str, int]:
                    if url.endswith("/alive"):
                        return ("alive", 200)
                    if url.endswith("/dead"):
                        return ("dead", 404)
                    return ("unknown", 403)

                mock_check.side_effect = fake_health

                # First test dry_run=True does not mutate DB
                dry_summary = check_shortlisted_links(store, limit=10, max_workers=2, dry_run=True)
                self.assertEqual(dry_summary["checked"], 3)
                self.assertEqual(dry_summary["alive"], 1)
                self.assertEqual(dry_summary["dead"], 1)
                self.assertEqual(dry_summary["unknown"], 1)
                self.assertEqual(dry_summary["marked_rejected"], 0)
                self.assertEqual(len(dry_summary["dead_samples"]), 1)

                row_dead = store.conn.execute("SELECT status FROM jobs WHERE id = ?", (id_dead,)).fetchone()
                self.assertEqual(row_dead["status"], "shortlisted")

                # Now run for real
                summary = check_shortlisted_links(store, limit=10, max_workers=2, dry_run=False)
                self.assertEqual(summary["marked_rejected"], 1)

                statuses = {
                    r["id"]: (r["status"], r["reject_reason"])
                    for r in store.conn.execute("SELECT id, status, reject_reason FROM jobs").fetchall()
                }
                self.assertEqual(statuses[id_alive][0], "shortlisted")
                self.assertEqual(statuses[id_dead], ("rejected", "LINK_DEAD_AUTO"))
                self.assertEqual(statuses[id_unknown][0], "watch")
                self.assertEqual(statuses[id_new][0], "new")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
