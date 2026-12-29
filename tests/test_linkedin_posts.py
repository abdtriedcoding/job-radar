"""Unit tests for the read-only LinkedIn Posts connector and pipeline integration."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from job_radar.config import LINKEDIN_POSTS_SITE, RunConfig
from job_radar.filters import evaluate_job
from job_radar.linkedin_posts_connector import (
    age_days_to_iso_date,
    extract_activity_id,
    extract_company_from_post,
    extract_emails_from_text,
    extract_external_apply_url,
    extract_role_and_track,
    is_hiring_post,
    map_hours_to_date_posted_filter,
    parse_relative_post_age_days,
    post_dict_to_raw_job,
)
from job_radar.scraper import build_search_cells
from job_radar.storage import extract_board_job_id


class TestLinkedInPostsConnector(unittest.TestCase):
    def test_map_hours_to_date_posted_filter(self) -> None:
        self.assertEqual(map_hours_to_date_posted_filter(12), "past-24h")
        self.assertEqual(map_hours_to_date_posted_filter(24), "past-24h")
        self.assertEqual(map_hours_to_date_posted_filter(168), "past-week")
        self.assertEqual(map_hours_to_date_posted_filter(336), "past-month")

    def test_parse_relative_post_age_days(self) -> None:
        self.assertEqual(parse_relative_post_age_days("Just now"), 0.0)
        self.assertEqual(parse_relative_post_age_days("now • Visible to anyone"), 0.0)
        self.assertAlmostEqual(parse_relative_post_age_days("30m") or 0.0, 30 / 1440, places=4)
        self.assertAlmostEqual(parse_relative_post_age_days("12h • Edited") or 0.0, 0.5, places=4)
        self.assertEqual(parse_relative_post_age_days("3d • Visible to anyone"), 3.0)
        self.assertEqual(parse_relative_post_age_days("1w"), 7.0)
        self.assertEqual(parse_relative_post_age_days("2mo"), 60.0)
        self.assertIsNone(parse_relative_post_age_days("Edited"))

    def test_extract_activity_id(self) -> None:
        self.assertEqual(extract_activity_id("urn:li:activity:7271234567890123456"), "7271234567890123456")
        self.assertEqual(
            extract_activity_id("https://www.linkedin.com/posts/jane-doe_hiring-activity-7279999999999999999-AbCd/"),
            "7279999999999999999",
        )
        self.assertEqual(
            extract_board_job_id(
                "linkedin_posts",
                "https://www.linkedin.com/feed/update/urn:li:activity:7275555555555555555/",
            ),
            "linkedin_posts:7275555555555555555",
        )

    def test_is_hiring_post_filters_noise(self) -> None:
        ok, _ = is_hiring_post("We're hiring a Full Stack Developer (React, Next.js, Node.js). Remote! Send CV to hr@acme.io")
        self.assertTrue(ok)

        ok, reason = is_hiring_post("#OpenToWork I am actively looking for a Frontend Developer role in Bengaluru.")
        self.assertFalse(ok)
        self.assertEqual(reason, "jobseeker_or_noise")

        ok, reason = is_hiring_post("Excited to share that I've joined Stripe as a Software Engineer!")
        self.assertFalse(ok)
        self.assertEqual(reason, "jobseeker_or_noise")

        # Strong employer hiring overrides casual phrase
        ok, _ = is_hiring_post("We are hiring a React Developer! If you're open to work, send your resume to hiring@startup.io")
        self.assertTrue(ok)

    def test_extract_emails_and_apply_url(self) -> None:
        text = (
            "Drop your CV at Hiring@AcmeStack.io or careers [at] acmestack [dot] io. "
            "Ignore noreply@acmestack.io. Apply: https://jobs.ashbyhq.com/acmestack/12345"
        )
        emails = extract_emails_from_text(text)
        self.assertEqual(emails, ["hiring@acmestack.io", "careers@acmestack.io"])
        apply_url = extract_external_apply_url(["https://www.linkedin.com/in/someone"], text)
        self.assertEqual(apply_url, "https://jobs.ashbyhq.com/acmestack/12345")

    def test_extract_role_and_company(self) -> None:
        text = "NovaLabs is hiring a Frontend Developer (React + Next.js + TypeScript). Fully remote!"
        title, track = extract_role_and_track(text)
        self.assertEqual(track, "Frontend")
        self.assertIn("Frontend", title)
        company = extract_company_from_post("Priya Nair", "Talent Lead at OtherCo", text, [])
        self.assertEqual(company, "NovaLabs")

    def test_post_dict_to_raw_job_and_evaluate_job(self) -> None:
        now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
        post = {
            "urn": "urn:li:activity:7280000000000000001",
            "url": "https://www.linkedin.com/feed/update/urn:li:activity:7280000000000000001/",
            "author_name": "Aarav Sharma",
            "author_headline": "Founder at ShipFast Labs",
            "author_url": "https://www.linkedin.com/in/aaravsharma",
            "age_text": "2d • Visible to anyone",
            "text": (
                "We're hiring a Full Stack Engineer (1-3 years experience)!\n"
                "Stack: TypeScript, React, Next.js, Node.js, NestJS, PostgreSQL.\n"
                "Location: Remote (Worldwide)\n"
                "Send your resume to hiring@shipfastlabs.io\n"
                "Apply: https://jobs.lever.co/shipfastlabs/abc"
            ),
            "links": ["https://jobs.lever.co/shipfastlabs/abc"],
        }
        job = post_dict_to_raw_job(post, search_pool="LI-FEED", max_age_days=7.0, now=now)
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job.site, "linkedin_posts")
        self.assertEqual(job.board_job_id, "linkedin_posts:7280000000000000001")
        self.assertEqual(job.date_posted, age_days_to_iso_date(2.0, now=now))
        self.assertEqual(job.emails_from_board, ["hiring@shipfastlabs.io"])
        self.assertEqual(job.job_url_direct, "https://jobs.lever.co/shipfastlabs/abc")
        self.assertTrue(job.is_remote)

        filt = evaluate_job(job, max_age_days=7)
        self.assertTrue(filt.passed, f"Expected post to pass filter, got reject={filt.reject_reason}")

        # Older than 7 days must be skipped
        stale_post = dict(post, age_text="2w • Visible to anyone")
        self.assertIsNone(post_dict_to_raw_job(stale_post, search_pool="LI-FEED", max_age_days=7.0, now=now))

    def test_build_search_cells_opt_in_and_uncapped(self) -> None:
        default_cells = build_search_cells(RunConfig())
        self.assertFalse(any(c["site"] == LINKEDIN_POSTS_SITE for c in default_cells))

        post_cells = build_search_cells(RunConfig(sites=(LINKEDIN_POSTS_SITE,), include_linkedin_posts=True))
        self.assertEqual(len(post_cells), 1)
        self.assertEqual(post_cells[0]["site"], LINKEDIN_POSTS_SITE)
        self.assertEqual(post_cells[0]["results_wanted"], 0)  # Uncapped


if __name__ == "__main__":
    unittest.main()
