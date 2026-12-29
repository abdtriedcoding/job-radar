"""Unit tests for job_radar.open_web_discovery (no live network)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import requests

from job_radar.open_web_discovery import (
    extract_emails,
    fetch_funding_signals,
    fetch_hn_hiring_jobs,
    fetch_reddit_hiring_jobs,
    parse_funding_rss,
    parse_hn_comment,
    parse_reddit_post,
    run_open_web_discovery,
    save_funding_signals,
)


def _mock_response(*, status_code: int = 200, json_data=None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    if status_code >= 400:
        err = requests.HTTPError(f"HTTP {status_code}")
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


SAMPLE_REDDIT_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>r/forhire</title>
  <entry>
    <id>t3_rss1</id>
    <title>[Hiring] Senior Next.js &amp; TypeScript Engineer at OrbitLabs (Remote)</title>
    <link href="https://www.reddit.com/r/forhire/comments/rss1/hiring_senior_nextjs/"/>
    <updated>2026-12-26T10:00:00+00:00</updated>
    <content type="html">&lt;p&gt;Remote worldwide. $120k-$150k. Email jobs [at] orbitlabs [dot] io&lt;/p&gt;</content>
    <author><name>/u/orbit_founder</name></author>
  </entry>
  <entry>
    <id>t3_rss2</id>
    <title>[For Hire] React &amp; Node.js Developer available now</title>
    <link href="https://www.reddit.com/r/forhire/comments/rss2/for_hire/"/>
    <updated>2026-12-26T09:00:00+00:00</updated>
    <content type="html">Looking for work</content>
  </entry>
</feed>
"""

SAMPLE_FUNDING_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>TechCrunch Startups</title>
    <item>
      <title>Acme AI raises $14M Series A to automate enterprise workflows</title>
      <link>https://techcrunch.com/2026/12/26/acme-ai-series-a/</link>
      <pubDate>Sat, 26 Dec 2026 08:30:00 +0000</pubDate>
      <description>The startup closed a $14M Series A round led by Example Ventures.</description>
    </item>
    <item>
      <title>NovaStack secures €5M Seed funding for developer tooling</title>
      <link>https://techcrunch.com/2026/12/25/novastack-seed/</link>
      <pubDate>Fri, 25 Dec 2026 12:00:00 +0000</pubDate>
      <description>Pre-revenue European startup backed by angel investors.</description>
    </item>
    <item>
      <title>Opinion: Why dark mode matters in dashboards</title>
      <link>https://techcrunch.com/2026/12/24/dark-mode-opinion/</link>
      <pubDate>Thu, 24 Dec 2026 11:00:00 +0000</pubDate>
      <description>Just a design commentary article with no investment news.</description>
    </item>
  </channel>
</rss>
"""


class TestEmailExtraction(unittest.TestCase):
    def test_extracts_plain_and_obfuscated_and_filters_noise(self) -> None:
        text = (
            "Reach out to careers@acme.ai or founder [at] acme [dot] io "
            "or hiring (at) beta (dot) dev. "
            "Ignore noreply@acme.ai, support@acme.ai, and personal@gmail.com."
        )
        emails = extract_emails(text)
        self.assertEqual(emails, ["careers@acme.ai", "founder@acme.io", "hiring@beta.dev"])


class TestHNAlogliaDiscovery(unittest.TestCase):
    def test_parse_hn_comment_obfuscated_email_and_fields(self) -> None:
        comment = {
            "id": 99001,
            "created_at": "2026-12-20T15:00:00.000Z",
            "text": (
                "VectorFlow | Senior Full-Stack Engineer (TypeScript, Next.js, AI) | "
                "REMOTE (Worldwide) | $140k - $175k<p>"
                "Apply at https://vectorflow.ai/careers or email hiring [at] vectorflow [dot] ai."
            ),
        }
        job = parse_hn_comment(comment)
        self.assertIsNotNone(job)
        assert job is not None
        self.assertEqual(job.site, "hn_open_web")
        self.assertEqual(job.board_job_id, "hn_open_web:99001")
        self.assertEqual(job.company, "VectorFlow")
        self.assertIn("Full-Stack Engineer", job.title)
        self.assertTrue(job.is_remote)
        self.assertEqual(job.job_url, "https://news.ycombinator.com/item?id=99001")
        self.assertEqual(job.job_url_direct, "https://vectorflow.ai/careers")
        self.assertEqual(job.emails_from_board, ["hiring@vectorflow.ai"])
        self.assertEqual(job.date_posted, "2026-12-20")
        self.assertIn("140k", job.salary_text)
        self.assertTrue(job.dedupe_key)

    def test_parse_hn_comment_filters_non_matching_stack_or_onsite(self) -> None:
        onsite_only = {
            "id": 1,
            "text": "ShopCo | React & Node.js Engineer | ONSITE NYC only | jobs@shopco.com",
        }
        wrong_stack = {
            "id": 2,
            "text": "DataCo | COBOL Mainframe Engineer | REMOTE | jobs@dataco.com",
        }
        deleted = {"id": 3, "deleted": True, "text": "TypeScript Remote"}
        self.assertIsNone(parse_hn_comment(onsite_only))
        self.assertIsNone(parse_hn_comment(wrong_stack))
        self.assertIsNone(parse_hn_comment(deleted))

    def test_fetch_hn_hiring_jobs_end_to_end_mocked(self) -> None:
        session = MagicMock()
        session.get.side_effect = [
            _mock_response(
                json_data={
                    "hits": [
                        {"objectID": "1111", "title": "Random Ask HN"},
                        {"objectID": "4242", "title": "Ask HN: Who is hiring? (December 2026)"},
                    ]
                }
            ),
            _mock_response(
                json_data={
                    "id": 4242,
                    "children": [
                        {
                            "id": 5001,
                            "created_at": "2026-12-21T10:00:00Z",
                            "text": "StackAI | Founding TypeScript / React Engineer | Remote | jobs@stackai.dev",
                        },
                        {
                            "id": 5002,
                            "text": "OldCorp | Onsite Java Engineer | Boston | hr@oldcorp.com",
                        },
                    ],
                }
            ),
        ]

        jobs, meta = fetch_hn_hiring_jobs(session, max_comments=10, timeout=5.0)
        self.assertEqual(meta["hn_story_id"], "4242")
        self.assertEqual(meta["hn_comments_scanned"], 2)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "StackAI")
        self.assertEqual(meta["errors"], [])


class TestRedditHiringDiscovery(unittest.TestCase):
    def test_parse_reddit_post_accepts_hiring_and_ignores_for_hire(self) -> None:
        hiring = parse_reddit_post(
            post_id="abc123",
            title="[Hiring] Full-Stack NestJS & React Engineer at CloudPulse (Remote)",
            body="Apply via https://cloudpulse.io/jobs or talent@cloudpulse.io",
            permalink="/r/forhire/comments/abc123/hiring_fullstack/",
            created_utc=1766736000,
            subreddit="forhire",
            author="cp_cto",
        )
        for_hire = parse_reddit_post(
            post_id="def456",
            title="[For Hire] TypeScript & Next.js Freelancer",
            body="Available for contract work",
            permalink="/r/forhire/comments/def456/for_hire/",
            created_utc=1766736000,
            subreddit="forhire",
        )
        self.assertIsNotNone(hiring)
        assert hiring is not None
        self.assertEqual(hiring.site, "reddit_hiring")
        self.assertEqual(hiring.company, "CloudPulse")
        self.assertTrue(hiring.is_remote)
        self.assertEqual(hiring.emails_from_board, ["talent@cloudpulse.io"])
        self.assertIsNone(for_hire)

    def test_fetch_reddit_falls_back_to_rss_on_403(self) -> None:
        session = MagicMock()

        def fake_get(url: str, **kwargs):
            if "/new.json" in url:
                return _mock_response(status_code=403)
            if "/r/forhire/new/.rss" in url:
                return _mock_response(status_code=200, text=SAMPLE_REDDIT_RSS)
            return _mock_response(status_code=429)

        session.get.side_effect = fake_get
        jobs, meta = fetch_reddit_hiring_jobs(session, subreddits=("forhire", "webdev"), timeout=5.0)
        self.assertEqual(meta["reddit_fallbacks"], 2)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "OrbitLabs")
        self.assertEqual(jobs[0].emails_from_board, ["jobs@orbitlabs.io"])
        self.assertTrue(any("429" in e for e in meta["errors"]))


class TestFundingSignalsDiscovery(unittest.TestCase):
    def test_parse_funding_rss_filters_and_extracts(self) -> None:
        signals, scanned = parse_funding_rss(SAMPLE_FUNDING_RSS, "techcrunch")
        self.assertEqual(scanned, 3)
        self.assertEqual(len(signals), 2)
        self.assertEqual(signals[0]["company"], "Acme AI")
        self.assertEqual(signals[0]["source"], "techcrunch")
        self.assertEqual(signals[0]["published_at"], "2026-12-26")
        self.assertEqual(signals[1]["company"], "NovaStack")
        self.assertEqual(signals[1]["published_at"], "2026-12-25")

    def test_fetch_and_save_funding_signals(self) -> None:
        session = MagicMock()
        session.get.return_value = _mock_response(status_code=200, text=SAMPLE_FUNDING_RSS)

        signals, meta = fetch_funding_signals(
            session,
            feeds={"techcrunch": "https://example.com/feed.xml"},
            timeout=5.0,
        )
        self.assertEqual(meta["funding_signals"], 2)
        self.assertEqual(meta["errors"], [])

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "funding_signals.json"
            save_funding_signals(signals, out_path)
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0]["company"], "Acme AI")


class TestRunOpenWebDiscovery(unittest.TestCase):
    def test_graceful_handling_of_network_errors(self) -> None:
        session = MagicMock()
        session.get.side_effect = requests.ConnectionError("network down")

        jobs, signals, stats = run_open_web_discovery(max_hn_comments=10, timeout=1.0, session=session)
        self.assertEqual(jobs, [])
        self.assertEqual(signals, [])
        self.assertEqual(stats["total_jobs"], 0)
        self.assertEqual(stats["funding_signals"], 0)
        self.assertGreaterEqual(len(stats["errors"]), 1)

    def test_combined_discovery_and_dedupe(self) -> None:
        session = MagicMock()

        def fake_get(url: str, **kwargs):
            if "search_by_date" in url:
                return _mock_response(
                    json_data={"hits": [{"objectID": "777", "title": "Ask HN: Who is hiring? (Dec 2026)"}]}
                )
            if "/items/777" in url:
                return _mock_response(
                    json_data={
                        "children": [
                            {
                                "id": 1001,
                                "created_at": "2026-12-26T00:00:00Z",
                                "text": "OrbitLabs | Senior Next.js & TypeScript Engineer | Remote | jobs@orbitlabs.io",
                            }
                        ]
                    }
                )
            if "reddit.com/r/forhire/new.json" in url:
                return _mock_response(
                    json_data={
                        "data": {
                            "children": [
                                {
                                    "data": {
                                        "id": "r1",
                                        "title": "[Hiring] Senior Next.js & TypeScript Engineer at OrbitLabs",
                                        "selftext": "Remote worldwide. jobs@orbitlabs.io",
                                        "permalink": "/r/forhire/comments/r1/",
                                        "created_utc": 1766736000,
                                    }
                                }
                            ]
                        }
                    }
                )
            if "reddit.com" in url:
                return _mock_response(json_data={"data": {"children": []}})
            if "techcrunch.com" in url:
                return _mock_response(text=SAMPLE_FUNDING_RSS)
            if "eu-startups.com" in url:
                return _mock_response(status_code=500)
            return _mock_response(status_code=404)

        session.get.side_effect = fake_get
        jobs, signals, stats = run_open_web_discovery(max_hn_comments=25, timeout=2.0, session=session)
        self.assertEqual(stats["hn_jobs"], 1)
        self.assertEqual(stats["reddit_jobs"], 1)
        # Same normalized title/company/remote dedupes to 1
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(signals), 2)
        self.assertEqual(stats["total_jobs"], 1)
        self.assertTrue(any("eu_startups" in e for e in stats["errors"]))


if __name__ == "__main__":
    unittest.main()
