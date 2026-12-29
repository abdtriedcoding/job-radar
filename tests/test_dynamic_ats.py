"""Unit tests for dynamic ATS board dorking, persistence, and JSON polling."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from job_radar.dynamic_ats import (
    dork_ats_boards,
    extract_ats_slug,
    load_discovered_boards,
    poll_discovered_ats_jobs,
    register_discovered_boards,
    run_dynamic_ats_discovery,
)
from job_radar.models import RawJob


def _mock_response(status_code: int = 200, text: str = "", json_data=None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    return resp


class TestExtractAtsSlug(unittest.TestCase):
    def test_supported_platforms(self) -> None:
        cases = [
            ("https://jobs.ashbyhq.com/linear/abc-123", ("ashby", "linear")),
            ("https://api.ashbyhq.com/posting-api/job-board/vercel", ("ashby", "vercel")),
            ("https://boards.greenhouse.io/stripe/jobs/12345", ("greenhouse", "stripe")),
            ("https://job-boards.greenhouse.io/gitlab", ("greenhouse", "gitlab")),
            ("https://boards.greenhouse.io/embed/job_board?for=datadog", ("greenhouse", "datadog")),
            ("https://boards-api.greenhouse.io/v1/boards/figma/jobs?content=true", ("greenhouse", "figma")),
            ("https://jobs.lever.co/supabase/role-id", ("lever", "supabase")),
            ("https://jobs.eu.lever.co/klarna", ("lever", "klarna")),
            ("https://api.lever.co/v0/postings/netflix?mode=json", ("lever", "netflix")),
            ("https://apply.workable.com/acme-corp/j/ABC123/", ("workable", "acme-corp")),
            ("https://apply.workable.com/api/v3/accounts/acme-corp/jobs", ("workable", "acme-corp")),
            ("https://coolco.teamtailor.com/jobs/123-engineer", ("teamtailor", "coolco")),
            ("https://jobs.teamtailor.com/nordic-dev/jobs/999", ("teamtailor", "nordic-dev")),
            ("https://brightlab.recruitee.com/o/fullstack-dev", ("recruitee", "brightlab")),
            ("https://nova.pinpointhq.com/en/postings/xyz", ("pinpointhq", "nova")),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(extract_ats_slug(url), expected)

    def test_non_matching_and_reserved_urls(self) -> None:
        invalid_urls = [
            "",
            "https://example.com/careers",
            "https://boards.greenhouse.io/",
            "https://apply.workable.com/api",
            "https://www.teamtailor.com/en/",
            "https://jobs.ashbyhq.com/embed",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertEqual(extract_ats_slug(url), ("", ""))


class TestBoardPersistence(unittest.TestCase):
    def test_register_dedupe_and_preserve_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "discovered_ats_boards.json"
            self.assertEqual(load_discovered_boards(path), [])

            initial = [
                {
                    "platform": "ashby",
                    "slug": "Linear",
                    "company": "Linear",
                    "source": "ddg_dork",
                    "discovered_at": "2026-12-01T10:00:00Z",
                    "last_polled_at": "2026-12-02T12:00:00Z",
                },
                {
                    "platform": "greenhouse",
                    "slug": "stripe",
                    "source": "seed",
                    "discovered_at": "2026-12-01T11:00:00Z",
                    "last_polled_at": "",
                },
            ]
            merged, added = register_discovered_boards(initial, path)
            self.assertEqual(added, 2)
            self.assertEqual(len(merged), 2)

            # Re-register Linear with a different source & empty last_polled_at + add Lever board
            incoming = [
                {
                    "platform": "ashby",
                    "slug": "linear",
                    "source": "manual_import",
                    "discovered_at": "2026-12-27T00:00:00Z",
                    "last_polled_at": "",
                },
                {
                    "platform": "lever",
                    "slug": "supabase",
                    "source": "ddg_dork",
                    "discovered_at": "2026-12-27T00:00:00Z",
                    "last_polled_at": "",
                },
            ]
            merged2, added2 = register_discovered_boards(incoming, path)
            self.assertEqual(added2, 1)
            self.assertEqual(len(merged2), 3)

            by_key = {(b["platform"], b["slug"]): b for b in load_discovered_boards(path)}
            linear = by_key[("ashby", "linear")]
            self.assertEqual(linear["source"], "ddg_dork")
            self.assertEqual(linear["discovered_at"], "2026-12-01T10:00:00Z")
            self.assertEqual(linear["last_polled_at"], "2026-12-02T12:00:00Z")

            # Verify valid JSON written on disk
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(raw, list)
            self.assertEqual(len(raw), 3)


class TestDorkAtsBoards(unittest.TestCase):
    def test_ddg_html_link_extraction_and_uddg_unwrap(self) -> None:
        html = """
        <html><body>
          <div class="result">
            <h2 class="result__title">
              <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fjobs.ashbyhq.com%2Flinear%2Fjob-1">Linear</a>
            </h2>
          </div>
          <div class="result">
            <h2 class="result__title">
              <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fboards.greenhouse.io%2Fstripe%2Fjobs%2F42">Stripe</a>
            </h2>
          </div>
          <div class="result">
            <h2 class="result__title">
              <a class="result__a" href="https://jobs.ashbyhq.com/linear/job-2">Linear duplicate</a>
            </h2>
          </div>
          <div class="result">
            <h2 class="result__title">
              <a class="result__a" href="https://example.com/not-an-ats">Ignore me</a>
            </h2>
          </div>
        </body></html>
        """
        mock_sess = MagicMock()
        mock_sess.get.return_value = _mock_response(200, text=html)

        with patch("job_radar.dynamic_ats.requests.Session", return_value=mock_sess):
            boards = dork_ats_boards(
                queries=['site:jobs.ashbyhq.com "TypeScript" "remote"'],
                max_results_per_query=10,
                min_delay=0,
                max_delay=0,
            )

        self.assertEqual(len(boards), 2)
        keys = {(b["platform"], b["slug"]) for b in boards}
        self.assertEqual(keys, {("ashby", "linear"), ("greenhouse", "stripe")})
        for b in boards:
            self.assertEqual(b["source"], "ddg_dork")
            self.assertTrue(b["discovered_at"])

    def test_graceful_failure_on_429_and_403(self) -> None:
        for code in (429, 403):
            with self.subTest(status_code=code):
                mock_sess = MagicMock()
                mock_sess.get.return_value = _mock_response(code, text="Blocked")
                with patch("job_radar.dynamic_ats.requests.Session", return_value=mock_sess):
                    boards = dork_ats_boards(
                        queries=["q1", "q2"],
                        min_delay=0,
                        max_delay=0,
                    )
                self.assertEqual(boards, [])
                # Should stop immediately on 429/403 instead of hammering the second query
                self.assertEqual(mock_sess.get.call_count, 1)

    def test_graceful_failure_on_exception(self) -> None:
        mock_sess = MagicMock()
        mock_sess.get.side_effect = requests.ConnectionError("boom")
        with patch("job_radar.dynamic_ats.requests.Session", return_value=mock_sess):
            boards = dork_ats_boards(queries=["q1"], min_delay=0, max_delay=0)
        self.assertEqual(boards, [])

    def test_graceful_abort_on_captcha_html(self) -> None:
        mock_sess = MagicMock()
        mock_sess.get.return_value = _mock_response(
            200,
            text="<html><body>Bots use DuckDuckGo too — please complete the following challenge</body></html>",
        )
        with patch("job_radar.dynamic_ats.requests.Session", return_value=mock_sess):
            boards = dork_ats_boards(queries=["q1"], min_delay=0, max_delay=0)
        self.assertEqual(boards, [])


class TestPollDiscoveredAtsJobs(unittest.TestCase):
    def test_greenhouse_lever_ashby_parsing_and_error_isolation(self) -> None:
        gh_payload = {
            "jobs": [
                {
                    "id": 101,
                    "title": "Senior Full Stack Engineer (Next.js / NestJS)",
                    "location": {"name": "Remote - Worldwide"},
                    "content": "<p>Build with TypeScript and React.</p>",
                    "absolute_url": "https://boards.greenhouse.io/stripe/jobs/101",
                    "updated_at": "2026-12-20T08:00:00Z",
                }
            ]
        }
        lever_payload = [
            {
                "id": "lv-202",
                "text": "Backend Engineer (Node.js)",
                "categories": {"location": "London, UK"},
                "workplaceType": "remote",
                "description": "<p>Scale APIs.</p>",
                "descriptionPlain": "Scale APIs.",
                "hostedUrl": "https://jobs.lever.co/supabase/lv-202",
                "createdAt": 1734681600000,
            }
        ]
        ashby_payload = {
            "jobs": [
                {
                    "id": "ab-303",
                    "title": "Product Engineer (TypeScript)",
                    "location": "Remote",
                    "isRemote": True,
                    "descriptionHtml": "<p>Ship fast.</p>",
                    "jobUrl": "https://jobs.ashbyhq.com/linear/ab-303",
                    "publishedAt": "2026-12-21T12:00:00Z",
                    "compensation": {"compensationTierSummary": "$140K – $180K"},
                }
            ]
        }

        def fake_get(url: str, headers=None, timeout=None):
            if "boards-api.greenhouse.io/v1/boards/stripe/jobs" in url:
                return _mock_response(200, json_data=gh_payload)
            if "api.lever.co/v0/postings/supabase" in url:
                return _mock_response(200, json_data=lever_payload)
            if "api.ashbyhq.com/posting-api/job-board/linear" in url:
                return _mock_response(200, json_data=ashby_payload)
            return _mock_response(404)

        def fake_post(url: str, json=None, headers=None, timeout=None):
            return _mock_response(429)

        boards = [
            {"platform": "greenhouse", "slug": "stripe", "company": "Stripe"},
            {"platform": "lever", "slug": "supabase", "company": "Supabase"},
            {"platform": "ashby", "slug": "linear", "company": "Linear"},
            {"platform": "workable", "slug": "ratelimited", "company": "RateLimited"},
        ]

        with (
            patch("job_radar.dynamic_ats.requests.get", side_effect=fake_get),
            patch("job_radar.dynamic_ats.requests.post", side_effect=fake_post),
        ):
            jobs = poll_discovered_ats_jobs(boards, timeout=5.0, max_workers=4)

        self.assertEqual(len(jobs), 3)
        self.assertTrue(all(isinstance(j, RawJob) for j in jobs))
        by_id = {j.board_job_id: j for j in jobs}

        gh = by_id["gh:stripe:101"]
        self.assertEqual(gh.site, "ats")
        self.assertEqual(gh.company, "Stripe")
        self.assertTrue(gh.is_remote)
        self.assertEqual(gh.date_posted, "2026-12-20")
        self.assertIn("TypeScript", gh.description)
        self.assertTrue(gh.dedupe_key)

        lv = by_id["lever:supabase:lv-202"]
        self.assertEqual(lv.company, "Supabase")
        self.assertTrue(lv.is_remote)
        self.assertEqual(lv.role_track, "Backend")
        self.assertTrue(lv.date_posted)

        ab = by_id["ashby:linear:ab-303"]
        self.assertEqual(ab.company, "Linear")
        self.assertTrue(ab.is_remote)
        self.assertEqual(ab.salary_text, "$140K – $180K")
        self.assertEqual(ab.date_posted, "2026-12-21")

    def test_run_dynamic_ats_discovery_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "discovered_ats_boards.json"
            discovered = [
                {"platform": "ashby", "slug": "linear", "source": "ddg_dork"},
            ]
            ashby_payload = {
                "jobs": [
                    {
                        "id": "ab-1",
                        "title": "React Engineer",
                        "location": "Remote",
                        "isRemote": True,
                        "descriptionPlain": "Remote React role.",
                        "jobUrl": "https://jobs.ashbyhq.com/linear/ab-1",
                        "publishedAt": "2026-12-22T00:00:00Z",
                    }
                ]
            }
            with (
                patch("job_radar.dynamic_ats.dork_ats_boards", return_value=discovered),
                patch(
                    "job_radar.dynamic_ats.requests.get",
                    return_value=_mock_response(200, json_data=ashby_payload),
                ),
            ):
                jobs, stats = run_dynamic_ats_discovery(boards_path=path, dork=True, max_poll=10)

            self.assertEqual(len(jobs), 1)
            self.assertEqual(stats["boards_discovered"], 1)
            self.assertEqual(stats["boards_new"], 1)
            self.assertEqual(stats["boards_total"], 1)
            self.assertEqual(stats["boards_polled"], 1)
            self.assertEqual(stats["jobs_found"], 1)

            saved = load_discovered_boards(path)
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0]["last_polled_at"])


if __name__ == "__main__":
    unittest.main()
