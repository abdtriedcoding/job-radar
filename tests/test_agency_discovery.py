"""Unit tests for the self-expanding agency & studio discovery engine (no live network)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from job_radar.agency_discovery import (
    TIER_1_DIRECT_INTL,
    TIER_2_BRIDGE_INDIA,
    auto_mine_agency_ats,
    classify_agency_tier,
    discover_agencies_from_web,
    run_agency_discovery,
)
from job_radar.storage import JobStore


def _make_response(text: str, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    return resp


class TestAgencyDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.store = JobStore(self.tmp_dir / "test_jobs.db")
        self.boards_path = self.tmp_dir / "discovered_ats_boards.json"

    def tearDown(self) -> None:
        self.store.close()
        self._tmp.cleanup()

    def test_classify_agency_tier(self) -> None:
        self.assertEqual(
            classify_agency_tier("UK", "Boutique Next.js & TypeScript agency in London"),
            TIER_1_DIRECT_INTL,
        )
        self.assertEqual(
            classify_agency_tier("US", "Vercel partner building AI SaaS apps"),
            TIER_1_DIRECT_INTL,
        )
        self.assertEqual(
            classify_agency_tier("UAE", "Dubai product studio for React and Node.js"),
            TIER_1_DIRECT_INTL,
        )
        self.assertEqual(
            classify_agency_tier("India", "Product engineering studio serving US and UK startups"),
            TIER_2_BRIDGE_INDIA,
        )
        self.assertEqual(
            classify_agency_tier("Global", "Bengaluru software studio building for US/UK startups"),
            TIER_2_BRIDGE_INDIA,
        )

    def test_discover_filters_noise_domains_and_unwraps_ddg_links(self) -> None:
        html = """
        <html><body>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fclutch.co%2Fdevelopers%2Fnextjs">Top Next.js Agencies - Clutch</a>
            <div class="result__snippet">Directory listing of agencies.</div>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.linkedin.com%2Fcompany%2Ffoo">Foo Studio LinkedIn</a>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fvercel.com%2Fpartners">Vercel Partners Directory</a>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fsanity.io%2Fagencies">Sanity Agencies</a>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fgithub.com%2Fsome%2Frepo">Awesome Next.js</a>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Facmebuild.co.uk%2F">Acme Build | Next.js &amp; Sanity Agency</a>
            <div class="result__snippet">London boutique studio building React, Next.js, TypeScript and AI apps.</div>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fbridgecraft.in%2F">BridgeCraft — India Software Studio</a>
            <div class="result__snippet">Bengaluru studio serving US and UK startups with Node.js and NestJS.</div>
          </div>
        </body></html>
        """
        mock_sess = MagicMock()
        mock_sess.get.return_value = _make_response(html, status_code=200)

        results = discover_agencies_from_web(
            queries=['"Next.js agency"'],
            max_per_query=10,
            delay=0,
            session=mock_sess,
        )
        domains = [r["domain"] for r in results]
        self.assertEqual(domains, ["acmebuild.co.uk", "bridgecraft.in"])

        uk_item, in_item = results
        self.assertEqual(uk_item["tier"], TIER_1_DIRECT_INTL)
        self.assertEqual(uk_item["country"], "UK")
        self.assertIn("next.js", uk_item["stack_tags"])
        self.assertIn("typescript", uk_item["stack_tags"])

        self.assertEqual(in_item["tier"], TIER_2_BRIDGE_INDIA)
        self.assertEqual(in_item["country"], "India")
        self.assertIn("nestjs", in_item["stack_tags"])

    def test_discover_gracefully_skips_blocked_response(self) -> None:
        mock_sess = MagicMock()
        mock_sess.get.return_value = _make_response(
            "<html><body>anomaly-modal: please verify you are human</body></html>",
            status_code=200,
        )
        results = discover_agencies_from_web(
            queries=["Vercel partner"],
            delay=0,
            session=mock_sess,
        )
        self.assertEqual(results, [])

    def test_run_agency_discovery_dedupes_existing_and_mines_ats(self) -> None:
        # Pre-seed an existing agency that should be deduplicated.
        self.store.upsert_agency(
            {
                "name": "Existing Studio",
                "slug": "existing-studio",
                "website": "https://existingstudio.com",
                "domain": "existingstudio.com",
                "country": "US",
                "careers_url": "https://existingstudio.com/careers",
            }
        )

        ddg_html = """
        <html><body>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexistingstudio.com%2F">Existing Studio</a>
            <div class="result__snippet">US Next.js consultancy.</div>
          </div>
          <div class="result">
            <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fnewlabs.dev%2F">NewLabs | Supabase Partner</a>
            <div class="result__snippet">Toronto boutique agency using React, Next.js and Supabase.</div>
          </div>
        </body></html>
        """
        search_sess = MagicMock()
        search_sess.get.return_value = _make_response(ddg_html, status_code=200)

        def fake_session_factory() -> MagicMock:
            s = MagicMock()

            def _get(url: str, timeout: float = 5.0, allow_redirects: bool = True) -> MagicMock:
                if "existingstudio.com" in url:
                    return _make_response(
                        '<a href="https://jobs.lever.co/existing-studio">Open roles</a>'
                    )
                if "newlabs.dev" in url:
                    return _make_response(
                        '<a href="https://boards.greenhouse.io/newlabs">Careers</a>'
                    )
                return _make_response("", status_code=404)

            s.get.side_effect = _get
            return s

        stats = run_agency_discovery(
            self.store,
            max_new=10,
            mine_ats=True,
            queries=["Supabase partner"],
            delay=0,
            boards_path=self.boards_path,
            session=search_sess,
            session_factory=fake_session_factory,
        )

        self.assertEqual(stats["candidates_found"], 2)
        self.assertEqual(stats["skipped_dupe"], 1)
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["ats_mined"], 2)
        self.assertEqual(len(stats["new_agencies"]), 1)
        self.assertEqual(stats["new_agencies"][0]["domain"], "newlabs.dev")

        # Verify SQLite agencies updated with ATS hints.
        rows = {
            r["domain"]: dict(r)
            for r in self.store.conn.execute("SELECT * FROM agencies").fetchall()
        }
        self.assertEqual(rows["existingstudio.com"]["ats_hint"], "lever")
        self.assertEqual(rows["existingstudio.com"]["ats_slug"], "existing-studio")
        self.assertEqual(rows["newlabs.dev"]["ats_hint"], "greenhouse")
        self.assertEqual(rows["newlabs.dev"]["ats_slug"], "newlabs")

        # Verify discovered_ats_boards.json written cleanly.
        self.assertTrue(self.boards_path.exists())
        boards = json.loads(self.boards_path.read_text(encoding="utf-8"))
        board_keys = {(b["ats"], b["slug"]) for b in boards}
        self.assertEqual(board_keys, {("lever", "existing-studio"), ("greenhouse", "newlabs")})

    def test_auto_mine_merges_without_duplicates(self) -> None:
        self.boards_path.write_text(
            json.dumps([{"name": "OldCo", "ats": "ashby", "slug": "oldco"}]),
            encoding="utf-8",
        )
        self.store.upsert_agency(
            {
                "name": "OldCo",
                "slug": "oldco",
                "website": "https://oldco.io",
                "domain": "oldco.io",
                "country": "US",
            }
        )
        self.store.upsert_agency(
            {
                "name": "FreshCo",
                "slug": "freshco",
                "website": "https://freshco.io",
                "domain": "freshco.io",
                "country": "Australia",
            }
        )

        def fake_session_factory() -> MagicMock:
            s = MagicMock()

            def _get(url: str, timeout: float = 5.0, allow_redirects: bool = True) -> MagicMock:
                if "oldco.io" in url:
                    return _make_response('<a href="https://jobs.ashbyhq.com/oldco">Jobs</a>')
                if "freshco.io" in url:
                    return _make_response('<a href="https://apply.workable.com/freshco">Join us</a>')
                return _make_response("", status_code=404)

            s.get.side_effect = _get
            return s

        found = auto_mine_agency_ats(
            self.store,
            agencies_limit=10,
            max_workers=2,
            boards_path=self.boards_path,
            session_factory=fake_session_factory,
        )
        self.assertEqual(len(found), 2)
        boards = json.loads(self.boards_path.read_text(encoding="utf-8"))
        self.assertEqual(len(boards), 2)
        self.assertEqual({(b["ats"], b["slug"]) for b in boards}, {("ashby", "oldco"), ("workable", "freshco")})


if __name__ == "__main__":
    unittest.main()
