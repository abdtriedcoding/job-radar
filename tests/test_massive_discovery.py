"""Unit tests for massive keyless open-source discovery engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from job_radar.massive_discovery import (
    discover_github_agency_orgs,
    fetch_remoteintech_companies,
    fetch_remoteok_jobs,
    parse_remoteintech_markdown,
    run_massive_discovery,
)
from job_radar.storage import JobStore


class _FakeResp:
    def __init__(self, status_code: int, text: str = "", json_data=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data

    def json(self):
        return self._json


class TestMassiveDiscovery(unittest.TestCase):
    def test_parse_remoteintech_markdown(self) -> None:
        md = """---
title: "Acme Studio"
slug: acme-studio
website: https://acmestudio.io/
careers_url: https://jobs.ashbyhq.com/acmestudio
region: europe
company_size: small
technologies:
  - typescript
  - react
  - nextjs
---
## Blur
"""
        parsed = parse_remoteintech_markdown(md)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["name"], "Acme Studio")
        self.assertEqual(parsed["domain"], "acmestudio.io")
        self.assertEqual(parsed["careers_url"], "https://jobs.ashbyhq.com/acmestudio")
        self.assertIn("typescript", parsed["technologies"])

    def test_fetch_remoteok_jobs_filters_stack_and_seniority(self) -> None:
        sess = MagicMock()
        sess.get.return_value = _FakeResp(
            200,
            json_data=[
                {"legal": "disclaimer"},
                {
                    "id": "101",
                    "position": "Full-Stack TypeScript Engineer",
                    "company": "Cool Studio",
                    "tags": ["typescript", "react", "node"],
                    "description": "Build Next.js and Node.js products.",
                    "location": "Worldwide",
                    "date": "2026-12-26T10:00:00+00:00",
                    "apply_url": "https://coolstudio.io/jobs/101",
                    "salary_min": 60000,
                    "salary_max": 90000,
                },
                {
                    "id": "102",
                    "position": "Senior Principal Java Architect",
                    "company": "BigBank",
                    "tags": ["java", "spring"],
                    "description": "Legacy enterprise Java.",
                    "apply_url": "https://bigbank.com/102",
                },
            ],
        )
        jobs = fetch_remoteok_jobs(session=sess)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].site, "remoteok")
        self.assertEqual(jobs[0].company, "Cool Studio")
        self.assertEqual(jobs[0].salary_text, "$60000-$90000")

    def test_discover_github_agency_orgs_skips_vercel_app(self) -> None:
        sess = MagicMock()

        def fake_get(url, params=None, headers=None, timeout=None):
            if "search/repositories" in url:
                return _FakeResp(
                    200,
                    json_data={
                        "items": [
                            {"owner": {"type": "Organization", "login": "goodagency"}, "homepage": "https://goodagency.dev"},
                            {"owner": {"type": "Organization", "login": "demoagency"}, "homepage": "https://demo.vercel.app"},
                            {"owner": {"type": "User", "login": "randomdev"}, "homepage": "https://randomdev.com"},
                        ]
                    },
                )
            if "/orgs/goodagency" in url:
                return _FakeResp(
                    200,
                    json_data={
                        "name": "Good Agency",
                        "blog": "https://goodagency.dev",
                        "email": "hello@goodagency.dev",
                        "location": "London, UK",
                        "html_url": "https://github.com/goodagency",
                    },
                )
            return _FakeResp(404)

        sess.get.side_effect = fake_get
        orgs = discover_github_agency_orgs(queries=("nextjs agency",), session=sess)
        self.assertEqual(len(orgs), 1)
        self.assertEqual(orgs[0]["domain"], "goodagency.dev")
        self.assertEqual(orgs[0]["primary_email"], "hello@goodagency.dev")


if __name__ == "__main__":
    unittest.main()
