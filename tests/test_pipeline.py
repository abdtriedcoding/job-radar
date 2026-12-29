"""Unit tests for deterministic filtering, cross-board deduplication, and email enrichment."""

from __future__ import annotations

import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from job_radar.config import RunConfig
from job_radar.connectors import (
    _scrape_hirist_cell,
    _scrape_instahyre_cell,
    _scrape_wellfound_cell,
    parse_hirist_detail_payload,
    parse_hirist_search_payload,
    parse_instahyre_detail_html,
    parse_instahyre_search_payload,
    parse_wellfound_detail_html,
    parse_wellfound_ssr_html,
)
from job_radar.enrichment import enrich_contacts, extract_valid_emails, infer_company_domain, parse_emails_from_html_pages
from job_radar.filters import evaluate_job, extract_experience_bounds
from job_radar.linkedin_connector import (
    _mark_blocked,
    _voyager_headers,
    build_voyager_search_query,
    is_linkedin_blocked,
    parse_guest_detail_html,
    parse_guest_search_html,
    parse_voyager_detail_payload,
    parse_voyager_search_payload,
    reset_linkedin_circuit,
    resolve_linkedin_transport,
    scrape_linkedin_cell,
)
from job_radar.models import FilterResult, RawJob
from job_radar.outreach import build_clean_email_draft, build_clean_email_html, build_gmail_draft_url, get_resume_pdf_path, normalize_resume_track, sanitize_cli_subject
from job_radar.scraper import build_search_cells
from job_radar.storage import JobStore, build_dedupe_key, extract_board_job_id
from job_radar.web import load_dashboard_state, render_dashboard_html


def _make_job(**overrides: object) -> RawJob:
    base = dict(
        site="indeed",
        board_job_id="indeed:abc123",
        title="Full Stack Developer",
        company="Creative Caffeine",
        location="Bengaluru, Karnataka, India",
        is_remote=False,
        date_posted="2026-12-16",
        job_url="https://in.indeed.com/viewjob?jk=abc123",
        job_url_direct="",
        company_url="",
        company_url_direct="",
        description="Looking for a Full Stack Developer with 2-4 years experience in React, TypeScript, Next.js, Node.js, and PostgreSQL. Email sonali.hn@creativecaffeine.in",
        salary_text="INR 10-15 LPA",
        emails_from_board=[],
        search_pool="IN-BLR-FS",
        role_track="FullStack",
        dedupe_key="",
    )
    base.update(overrides)
    job = RawJob(**base)  # type: ignore[arg-type]
    if not job.dedupe_key:
        job.dedupe_key = build_dedupe_key(job.title, job.company, job.location, job.is_remote)
    return job


class TestJobRadarPipeline(unittest.TestCase):
    def test_extract_board_job_ids(self) -> None:
        self.assertEqual(
            extract_board_job_id("indeed", "https://in.indeed.com/viewjob?jk=2dcf107b413f2514"),
            "indeed:2dcf107b413f2514",
        )
        self.assertEqual(
            extract_board_job_id("glassdoor", "https://www.glassdoor.co.in/job-listing/j?jl=1010354670843"),
            "glassdoor:1010354670843",
        )
        self.assertEqual(
            extract_board_job_id(
                "naukri",
                "https://www.naukri.com/job-listings-fullstack-developer-eclerx-161226039526",
            ),
            "naukri:161226039526",
        )
        self.assertEqual(
            extract_board_job_id(
                "hirist",
                "https://www.hirist.com/j/fullstack-react-developer-1689881",
            ),
            "hirist:1689881",
        )
        self.assertEqual(
            extract_board_job_id(
                "instahyre",
                "https://www.instahyre.com/job-424487-react-developer-at-acme-bangalore/",
            ),
            "instahyre:424487",
        )
        self.assertEqual(
            extract_board_job_id(
                "wellfound",
                "https://wellfound.com/jobs/5245275-frontend-engineer",
            ),
            "wellfound:5245275",
        )

    def test_filter_rejects_mumbai_unless_remote_or_target_hub(self) -> None:
        mumbai_job = _make_job(location="Mumbai, Maharashtra, India", is_remote=False)
        res = evaluate_job(mumbai_job)
        self.assertFalse(res.passed)
        self.assertEqual(res.reject_reason, "REJECT_EXCLUDED_CITY_MUMBAI")

        multi_city_job = _make_job(location="Bengaluru, Mumbai, India", is_remote=False)
        self.assertTrue(evaluate_job(multi_city_job).passed)

        remote_mumbai = _make_job(location="Mumbai, India", is_remote=True)
        self.assertTrue(evaluate_job(remote_mumbai).passed)

    def test_filter_rejects_senior_intern_wrong_stack_and_exp_5_plus(self) -> None:
        self.assertEqual(
            evaluate_job(_make_job(title="Senior Software Engineer", description="5+ years experience in React.")).reject_reason,
            "REJECT_SENIOR_TITLE",
        )
        self.assertEqual(evaluate_job(_make_job(title="Software Engineer III")).reject_reason, "REJECT_SENIOR_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="Frontend Intern")).reject_reason, "REJECT_INTERN_FRESHER_PARTTIME")
        self.assertEqual(evaluate_job(_make_job(title="Java Backend Developer")).reject_reason, "REJECT_WRONG_PRIMARY_STACK_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="Full Stack Engineer (Node.js + Flutter)")).reject_reason, "REJECT_WRONG_PRIMARY_STACK_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="AI Full Stack .Net ENGINEER")).reject_reason, "REJECT_WRONG_PRIMARY_STACK_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="React Native Full-Stack AI Application Developer")).reject_reason, "REJECT_WRONG_PRIMARY_STACK_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="Software Engineer II, In Test")).reject_reason, "REJECT_WRONG_PRIMARY_STACK_TITLE")
        self.assertEqual(evaluate_job(_make_job(title="AI Engineer", description="Build LangChain, RAG, LLM, and Vertex AI pipelines with Python.")).reject_reason, "REJECT_AI_NO_WEB_CORE")
        self.assertEqual(
            evaluate_job(_make_job(date_posted="2020-01-01"), max_age_days=14).reject_reason,
            "REJECT_STALE_POSTING",
        )
        self.assertEqual(evaluate_job(_make_job(salary_text="INR 200,000-350,000 yearly")).reject_reason, "REJECT_BELOW_SALARY_FLOOR")
        self.assertEqual(evaluate_job(_make_job(salary_text="INR 10,000-20,000 monthly")).reject_reason, "REJECT_BELOW_SALARY_FLOOR")
        # Glassdoor estimated salaries and parser glitches (<150k) must NOT be rejected.
        self.assertTrue(evaluate_job(_make_job(salary_text="INR 314,400-426,000 yearly", salary_source="estimated")).passed)
        self.assertTrue(evaluate_job(_make_job(salary_text="INR 80,000-125,000 yearly")).passed)
        # Senior title with explicit 1-3 yrs in JD survives; Senior without low exp rejects.
        senior_low_exp = _make_job(title="Senior Software Engineer - Frontend", description="Desired Experience: 1-3 years in React and TypeScript.")
        self.assertTrue(evaluate_job(senior_low_exp).passed)
        # Naukri Stage-1 empty description must not be rejected for NO_STACK_OVERLAP before Stage 2.
        stage1_short = _make_job(site="naukri", title="Software Developer", description="", skills=["Full Stack"])
        self.assertTrue(evaluate_job(stage1_short).passed)

        exp_6_job = _make_job(description="Requires 6-8 years of experience in React and Node.js.")
        res = evaluate_job(exp_6_job)
        self.assertFalse(res.passed)
        self.assertEqual(res.reject_reason, "REJECT_EXP_MIN_5_PLUS")

        # v2: 3-5 / 4-7 non-senior stretch is ALLOWED (flagged with negative signal) rather than hard-rejected.
        exp_4_job = _make_job(description="Requires 4-7 years of experience in React and TypeScript.")
        res_4 = evaluate_job(exp_4_job)
        self.assertTrue(res_4.passed)
        self.assertTrue(any("stretch-4+-yoe" in s for s in res_4.negative_signals))

        exp_5_7_job = _make_job(description="Minimum 5-7 years experience in React and Node.js.")
        self.assertEqual(evaluate_job(exp_5_7_job).reject_reason, "REJECT_EXP_MIN_5_PLUS")

        exp_5_yoe_job = _make_job(description="React and Node.js developer (Bangalore | 5+ YOE).")
        self.assertEqual(evaluate_job(exp_5_yoe_job).reject_reason, "REJECT_EXP_MIN_5_PLUS")

        exp_2_5_job = _make_job(description="Requires 2-5 years of experience in React and TypeScript.")
        self.assertTrue(evaluate_job(exp_2_5_job).passed)

        naukri_url_5_10 = _make_job(
            site="naukri",
            job_url="https://www.naukri.com/job-listings-fullstack-developer-acme-bengaluru-5-to-10-years-161226000001",
            description="Full Stack role with React and leverage of AI tools.",
        )
        res_url = evaluate_job(naukri_url_5_10)
        self.assertFalse(res_url.passed)
        self.assertEqual(res_url.reject_reason, "REJECT_EXP_MIN_5_PLUS")

    def test_keyword_word_boundary_does_not_match_leverage_as_rag(self) -> None:
        job = _make_job(description="Use React and TypeScript to leverage existing APIs.")
        res = evaluate_job(job)
        self.assertTrue(res.passed)
        self.assertIn("react", res.matched_keywords)
        self.assertNotIn("rag", res.matched_keywords)

    def test_cross_board_dedupe_with_state_code_location(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "test.db")
            try:
                indeed_job = _make_job(
                    site="indeed",
                    board_job_id="indeed:994b8d66b9f628a7",
                    location="KA, India",
                )
                filt = evaluate_job(indeed_job)
                self.assertTrue(filt.passed)
                store.insert_job(indeed_job, filt)

                glassdoor_job = _make_job(
                    site="glassdoor",
                    board_job_id="glassdoor:1010354670843",
                    location="Bengaluru, India",
                    job_url="https://www.glassdoor.co.in/job-listing/j?jl=1010354670843",
                )
                existing = store.is_known(glassdoor_job.board_job_id, glassdoor_job.dedupe_key)
                self.assertIsNotNone(existing)
                self.assertEqual(existing["board_job_id"], "indeed:994b8d66b9f628a7")
            finally:
                store.close()

    def test_email_extraction_ignores_ats_and_noreply(self) -> None:
        job = _make_job(
            job_url_direct="https://boards.greenhouse.io/acme/jobs/123",
            description="Apply at https://acme.io/careers or write to noreply@acme.io or talent@acme.io",
            emails_from_board=["careers@indeed.com"],
        )
        emails = extract_valid_emails(job)
        self.assertEqual(emails, ["talent@acme.io"])
        self.assertEqual(infer_company_domain(job, emails), "acme.io")

        enr = enrich_contacts(job, skip_mx=True)
        self.assertEqual(enr.email_source, "JD_EXTRACTED")
        self.assertEqual(enr.primary_email, "talent@acme.io")

    def test_inferred_domain_skips_greenhouse_when_no_email(self) -> None:
        job = _make_job(
            job_url_direct="https://grnh.se/g2v8nlhy1us",
            company_url_direct="https://capco.com",
            description="React and TypeScript role.",
            emails_from_board=[],
        )
        enr = enrich_contacts(job, skip_mx=True)
        self.assertEqual(enr.company_domain, "capco.com")
        # v2 safety rule: guessed aliases are NEVER promoted into primary_email or auto-drafted.
        self.assertEqual(enr.primary_email, "")
        self.assertEqual(enr.email_verified_status, "guessed")
        self.assertIn("careers@capco.com", enr.inferred_candidates)

    def test_researched_matrix_counts_and_naukri_stage1(self) -> None:
        cells = build_search_cells(RunConfig())
        by_site: dict[str, int] = {}
        for c in cells:
            by_site[c["site"]] = by_site.get(c["site"], 0) + 1
        # v2 matrix: 8 intl API/ATS/WFG sources + 12 indeed_intl markets (+IE/SE/CH/PL) + 6 India backup boards (no FAR, +AI/PROD/FOUND).
        self.assertEqual(
            by_site,
            {
                "himalayas": 1, "jobicy": 1, "remotive": 1, "arbeitnow": 1, "wwr": 1, "hn": 1, "remoteok": 1, "ats": 1, "wellfound_global": 1,
                "indeed_intl": 12,
                "indeed": 13, "glassdoor": 44, "naukri": 69, "hirist": 11, "instahyre": 12, "wellfound": 5,
            },
        )
        two_stage = {"naukri", "hirist", "instahyre", "wellfound", "linkedin"}
        self.assertTrue(all(c["fetch_description"] is False for c in cells if c["site"] in two_stage))
        self.assertTrue(all(c["fetch_description"] is True for c in cells if c["site"] in {"indeed", "indeed_intl", "glassdoor"}))
        self.assertTrue(all("," not in c["location"] for c in cells if c["site"] == "naukri"))

    def test_naukri_stage1_rejects_5plus_experience_range_without_jd(self) -> None:
        naukri_srp = _make_job(
            site="naukri",
            board_job_id="naukri:999000111222",
            title="Fullstack Engineer",
            location="Bengaluru, India",
            description="",
            experience_range="6-9 Yrs",
            skills=["React.js", "Node.js", "TypeScript"],
            job_url="https://www.naukri.com/job-listings-fullstack-engineer-acme-bengaluru-999000111222",
        )
        res = evaluate_job(naukri_srp)
        self.assertFalse(res.passed)
        self.assertEqual(res.reject_reason, "REJECT_EXP_MIN_5_PLUS")

        naukri_srp_ok = _make_job(
            site="naukri",
            board_job_id="naukri:999000111223",
            title="Fullstack Engineer",
            location="Bengaluru, India",
            description="",
            experience_range="2-4 Yrs",
            skills=["React.js", "Node.js", "TypeScript"],
            job_url="https://www.naukri.com/job-listings-fullstack-engineer-acme-bengaluru-999000111223",
        )
        res_ok = evaluate_job(naukri_srp_ok)
        self.assertTrue(res_ok.passed)
        self.assertIn("typescript", res_ok.matched_keywords)

    def test_leak_fixes_non_target_cities_emails_and_jd_stack(self) -> None:
        mohali_job = _make_job(location="Mohali, India", is_remote=False)
        self.assertEqual(evaluate_job(mohali_job).reject_reason, "REJECT_EXCLUDED_CITY")

        java_jd = _make_job(
            title="AI Native Software Engineer",
            description="Must have skills : Java Full Stack Development. 3+ years experience.",
        )
        self.assertEqual(evaluate_job(java_jd).reject_reason, "REJECT_JD_JAVA_PRIMARY")

        accomm_job = _make_job(
            description="React and TypeScript role. Contact accommodations@five9.com or name@cvent.com",
            emails_from_board=["accommodations@five9.com"],
        )
        self.assertEqual(extract_valid_emails(accomm_job), [])

        # Glued heading experience strings from LinkedIn HTML still parse cleanly.
        self.assertEqual(extract_experience_bounds("Ideal Candidate Profile2-4 years of React experience.")[:2], (2.0, 4.0))
        self.assertEqual(extract_experience_bounds("related field1+ years of experience")[:2], (1.0, None))

        # VC firm 'Bedrock' or Vertex AI alongside core React/Node/TypeScript must not trigger REJECT_AI_HEAVY_ROLE.
        vc_job = _make_job(title="Software Engineer II", description="Investors include Bedrock. Build React apps with 2-3 years experience.")
        self.assertTrue(evaluate_job(vc_job).passed)
        ai_web_job = _make_job(title="Forward Deployed Engineer", description="Build React, TypeScript, Node.js, NestJS apps with Vertex AI, 2 years experience.")
        self.assertTrue(evaluate_job(ai_web_job).passed)

        # URL-encoded mailto addresses unquote cleanly and shortener/form domains are ignored.
        decoded = parse_emails_from_html_pages([("/careers", "<a href='mailto:%20ask.careers@acme.com'>Careers</a>")])
        self.assertEqual([em for em, _, _ in decoded], ["ask.careers@acme.com"])
        noise_job = _make_job(
            description="Apply at https://tally.so/r/abc or https://lnkd.in/xyz or https://youtu.be/123 or medium.com/@acme",
            emails_from_board=[],
        )
        self.assertEqual(infer_company_domain(noise_job, []), "")

    def test_web_dashboard_state_and_tracking_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "web_test.db"
            store = JobStore(db_path)
            try:
                job = _make_job()
                filt = evaluate_job(job)
                row_id = store.insert_job(job, filt)
                store.apply_curation(row_id, "APPLY", 90, "FullStack", "Great fit", "", "Subj", "Body")
                store.update_tracking(row_id, status="applied", email_sent=True, notes="Sent today", outcome="interview")
                store.record_daily_run("2026-12-16_test", ["indeed"], 3, 10, 2, 3, 5)
            finally:
                store.close()

            state = load_dashboard_state(db_path)
            self.assertEqual(len(state["runs"]), 1)
            self.assertEqual(len(state["jobs"]), 1)
            self.assertEqual(state["jobs"][0]["status"], "applied")
            self.assertTrue(state["jobs"][0]["email_sent"])
            self.assertTrue(bool(state["jobs"][0]["email_sent_at"]))
            self.assertEqual(state["jobs"][0]["outcome"], "interview")
            self.assertTrue(bool(state["jobs"][0]["outcome_at"]))
            self.assertEqual(state["jobs"][0]["notes"], "Sent today")

            html = render_dashboard_html(db_path, static=False)
            self.assertIn("Job Radar", html)
            self.assertIn("Creative Caffeine", html)

    def test_dashboard_excludes_rejected_rows_uniformly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dash_review.db"
            store = JobStore(db_path)
            try:
                kept = _make_job(
                    site="linkedin",
                    board_job_id="linkedin:4500000001",
                    job_url="https://www.linkedin.com/jobs/view/4500000001",
                    title="Full Stack Developer",
                )
                kept_id = store.insert_job(kept, evaluate_job(kept))
                store.apply_curation(kept_id, "APPLY", 88, "FullStack", "Great React/Node match")

                discarded = _make_job(
                    site="linkedin",
                    board_job_id="linkedin:4500000002",
                    job_url="https://www.linkedin.com/jobs/view/4500000002",
                    title="Full Stack Developer",
                )
                disc_id = store.insert_job(discarded, evaluate_job(discarded))
                store.conn.execute(
                    "UPDATE jobs SET status='rejected', verdict='REJECT', reject_reason=? WHERE id=?",
                    ("LLM_DISCARDED: Java backend role", disc_id),
                )
                store.conn.commit()
            finally:
                store.close()

            state = load_dashboard_state(db_path)
            self.assertEqual(len(state["jobs"]), 1)
            self.assertEqual(state["jobs"][0]["id"], kept_id)
            self.assertEqual(state["jobs"][0]["status"], "shortlisted")
            html = render_dashboard_html(db_path, static=False)
            self.assertNotIn("LinkedIn sweep", html)

    def test_native_connector_payload_parsers_and_stage2(self) -> None:
        # 1. Hirist Stage 1 + Stage 2
        hirist_payload = {
            "data": [
                {
                    "id": 1689001,
                    "title": "Full Stack Engineer (React / Node)",
                    "min": 2,
                    "max": 4,
                    "minSal": 12,
                    "maxSal": 18,
                    "hideSal": 0,
                    "workFromHome": 0,
                    "creatorDomainName": "eucloid.com",
                    "companyData": {"companyName": "Eucloid Data"},
                    "locations": [{"name": "Gurgaon/Gurugram"}],
                    "tags": [{"name": "TypeScript"}, {"name": "React.js"}, {"name": "Node.js"}],
                    "jobDetailUrl": "https://www.hirist.com/j/full-stack-1689001",
                    "applyUrl": "",
                    "createdTimeMs": 1797390000000,
                }
            ]
        }
        hi_jobs, hit_old = parse_hirist_search_payload(
            hirist_payload, "HI-IN-FS", "FullStack", hours_old=168, now_epoch=1797400000.0
        )
        self.assertFalse(hit_old)
        self.assertEqual(len(hi_jobs), 1)
        self.assertEqual(hi_jobs[0].board_job_id, "hirist:1689001")
        self.assertEqual(hi_jobs[0].salary_text, "INR 1,200,000-1,800,000 yearly")
        self.assertEqual(infer_company_domain(hi_jobs[0], []), "eucloid.com")
        hi_jd = parse_hirist_detail_payload({"data": {"introText": "<p>Build <b>TypeScript</b> &amp; React apps.</p>"}})
        self.assertIn("TypeScript", hi_jd)

        # 2. Instahyre Stage 1 + Stage 2 JSON-LD
        instahyre_payload = {
            "objects": [
                {
                    "id": 512239,
                    "title": "Frontend Developer",
                    "locations": "Bengaluru",
                    "keywords": ["TypeScript", "React", "Next.js"],
                    "employer": {"company_name": "Acme Tech", "website_url": "https://acmetech.in"},
                    "public_url": "/job-512239-frontend-developer-at-acme-bengaluru/",
                }
            ]
        }
        ih_jobs = parse_instahyre_search_payload(instahyre_payload, "IN-IN-REACT", "Frontend")
        self.assertEqual(len(ih_jobs), 1)
        self.assertEqual(ih_jobs[0].board_job_id, "instahyre:512239")
        ih_html = (
            '<html><script type="application/ld+json">'
            '{"@type":"JobPosting","datePosted":"2026-12-16","experienceRequirements":{"monthsOfExperience":36},'
            '"description":"<p>Build React 19 and Next.js 15 dashboards.</p>"}'
            "</script></html>"
        )
        ih_det = parse_instahyre_detail_html(ih_html)
        self.assertEqual(ih_det["date_posted"], "2026-12-16")
        self.assertEqual(ih_det["experience_range"], "3+ years")
        self.assertIn("Next.js 15", ih_det["description"])

        # 3. Wellfound Stage 1 SSR + Stage 2 detail HTML
        wf_next = (
            '{"props":{"pageProps":{"apolloState":{"data":{'
            '"StartupResult:101":{"id":"101","name":"RocketAI","highlightedJobListings":[{"__ref":"JobListingSearchResult:555"}]},'
            '"JobListingSearchResult:555":{"id":"555","slug":"full-stack-engineer","title":"Full Stack Engineer",'
            '"locationNames":["India"],"remote":true,"yearsExperienceMin":2,"yearsExperienceMax":4,"liveStartAt":1797300000}'
            "}}}}}"
        )
        wf_html = f'<html><script id="__NEXT_DATA__">{wf_next}</script></html>'
        wf_jobs = parse_wellfound_ssr_html(wf_html, "WE-IN-FS", "FullStack")
        self.assertEqual(len(wf_jobs), 1)
        self.assertEqual(wf_jobs[0].board_job_id, "wellfound:555")
        self.assertEqual(wf_jobs[0].company, "RocketAI")
        self.assertTrue(wf_jobs[0].is_remote)
        wf_det = parse_wellfound_detail_html(
            '<html><div class="job-description">' + ("Next.js TypeScript Node.js " * 8) + "</div></html>"
        )
        self.assertIn("TypeScript", wf_det)

    def test_connector_pagination_regressions(self) -> None:
        """2026-12-18 audit fixes: Hirist must not stop paging at the first old
        (relevance-sorted) posting; Instahyre offset cap must scale with
        `wanted`; Wellfound must page past 2 and stop on a repeated page."""

        class _FakeResp:
            def __init__(self, payload=None, text=""):
                self._payload = payload
                self.text = text

            def json(self):
                return self._payload

        now_ms = int(time.time() * 1000)
        old_ms = now_ms - 72 * 3600 * 1000

        def hi_item(jid, created_ms):
            return {
                "id": jid,
                "title": "Full Stack Engineer (React / Node)",
                "companyData": {"companyName": "Acme"},
                "locations": [{"name": "Bengaluru"}],
                "tags": [{"name": "React"}],
                "jobDetailUrl": f"https://www.hirist.com/j/{jid}",
                "createdTimeMs": created_ms,
            }

        # 1. Hirist: page 0 has an old + a fresh posting, page 1 has a fresh one.
        page0 = {"data": [hi_item(111, old_ms), hi_item(222, now_ms)], "hasMore": True}
        page1 = {"data": [hi_item(333, now_ms)], "hasMore": False}
        hirist_cell = {
            "search_term": "Full Stack",
            "search_pool": "HI-IN-FS",
            "role_track": "FullStack",
            "results_wanted": 10,
        }
        with patch(
            "job_radar.connectors._safe_get",
            side_effect=[(_FakeResp(page0), None), (_FakeResp(page1), None)],
        ), patch("time.sleep"):
            jobs, errors = _scrape_hirist_cell(
                object(), hirist_cell, RunConfig(sites=("hirist",), hours_old=48)
            )
        self.assertEqual(errors, {})
        self.assertEqual({j.board_job_id for j in jobs}, {"hirist:222", "hirist:333"})

        # 2. Instahyre: wanted=210 must page past the old hard-coded 140 cap.
        calls = {"n": 0}

        def fake_instahyre_get(session, url, **kwargs):
            page = calls["n"]
            calls["n"] += 1
            objects = [
                {
                    "id": page * 35 + i + 1,
                    "title": "Frontend Developer",
                    "locations": "Bengaluru",
                    "keywords": ["React"],
                    "employer": {"company_name": "Acme"},
                    "public_url": f"/job-{page * 35 + i + 1}-frontend/",
                }
                for i in range(35)
            ]
            return _FakeResp({"objects": objects, "meta": {"next": "more"}}), None

        instahyre_cell = {
            "search_term": "React",
            "search_pool": "IN-IN-REACT",
            "role_track": "Frontend",
            "results_wanted": 210,
        }
        with patch("job_radar.connectors._safe_get", side_effect=fake_instahyre_get), patch("time.sleep"):
            jobs, errors = _scrape_instahyre_cell(object(), instahyre_cell)
        self.assertEqual(errors, {})
        self.assertEqual(len(jobs), 210)
        self.assertEqual(calls["n"], 6)

        # 3. Wellfound: pages 1-2 fresh, page 3 repeats page 2 -> stop, keep 2.
        def wf_page(jid):
            nxt = (
                '{"props":{"pageProps":{"apolloState":{"data":{'
                f'"StartupResult:101":{{"id":"101","name":"RocketAI","highlightedJobListings":[{{"__ref":"JobListingSearchResult:{jid}"}}]}},'
                f'"JobListingSearchResult:{jid}":{{"id":"{jid}","slug":"full-stack-engineer","title":"Full Stack Engineer",'
                f'"locationNames":["India"],"remote":true,"liveStartAt":{int(time.time())}}}'
                "}}}}}"
            )
            return _FakeResp(text=f'<html><script id="__NEXT_DATA__">{nxt}</script></html>')

        wellfound_cell = {
            "search_term": "full-stack-engineer",
            "search_pool": "WE-IN-FS",
            "role_track": "FullStack",
            "results_wanted": 70,
        }
        with patch(
            "job_radar.connectors._safe_get",
            side_effect=[(wf_page(555), None), (wf_page(556), None), (wf_page(556), None)],
        ), patch("time.sleep"):
            jobs, errors = _scrape_wellfound_cell(
                object(), wellfound_cell, RunConfig(sites=("wellfound",), hours_old=48)
            )
        self.assertEqual(errors, {})
        self.assertEqual([j.board_job_id for j in jobs], ["wellfound:555", "wellfound:556"])

    def test_hr_first_html_email_ranking_bare_domain_and_outreach(self) -> None:
        # 1. Bare domain inside JD ignores React.js / Next.js and picks startup domain.
        bare_job = _make_job(
            description="Built with React.js, Next.js, Node.js. Learn more at roverhq.ai before applying.",
            emails_from_board=[],
        )
        self.assertEqual(infer_company_domain(bare_job, []), "roverhq.ai")

        # 2. HR-first ranking picks hr@ / Talent contact ahead of careers@ and ignores support@/info@.
        pages = [
            ("/contact", "<a href='mailto:info@acme.io'>Info</a><a href='mailto:careers@acme.io'>Careers</a>"),
            ("/careers", "<span>Human Resources Priya: <a href='mailto:priya@acme.io'>priya@acme.io</a> or <a href='mailto:hr@acme.io'>hr@acme.io</a></span>"),
        ]
        ranked = parse_emails_from_html_pages(pages)
        emails_only = [em for em, _, _ in ranked]
        self.assertNotIn("info@acme.io", emails_only)
        self.assertEqual(emails_only[0], "hr@acme.io")
        self.assertIn("priya@acme.io", emails_only)

        # 3. Corporate suffix dedupe matches `diconium group` and `Diconium Group GmbH`.
        self.assertEqual(
            build_dedupe_key("Fullstack Engineer", "diconium group", "Bengaluru, India"),
            build_dedupe_key("Fullstack Engineer", "Diconium Group GmbH", "Bengaluru, India"),
        )

        # 4. 3-PDF resume mapping maps AI -> FullStack PDF and clean drafts contain ONLY the profile portfolio URL.
        from job_radar.outreach import get_candidate_identity, get_portfolio_url, get_resume_pdf_map
        pdf_map = get_resume_pdf_map()
        cand = get_candidate_identity()
        portfolio = get_portfolio_url()
        self.assertEqual(normalize_resume_track("AI"), "AI (FullStack)")
        self.assertEqual(get_resume_pdf_path("AI"), pdf_map["FullStack"])
        self.assertEqual(get_resume_pdf_path("FE"), pdf_map["Frontend"])
        self.assertEqual(get_resume_pdf_path("BE"), pdf_map["Backend"])
        self.assertEqual(get_resume_pdf_path("FS"), pdf_map["FullStack"])

        subj, body = build_clean_email_draft({"title": "Applied AI & Full Stack", "company": "Acme", "resume_variant": "AI"})
        self.assertIn(f"More about me: {portfolio}", body)
        self.assertNotIn("github.com", body.lower())
        self.assertNotIn("linkedin.com", body.lower())
        self.assertNotIn("&", sanitize_cli_subject(subj))

        html_body = build_clean_email_html({"title": "Full Stack Engineer", "company": "Acme", "resume_variant": "FS"})
        self.assertIn("<strong>", html_body)
        self.assertNotIn("max-width", html_body.lower())
        self.assertIn(portfolio.rstrip("/"), html_body)
        self.assertNotIn("github.com", html_body.lower())
        self.assertNotIn("linkedin.com", html_body.lower())

        draft_url = build_gmail_draft_url("r-104207023230140801", thread_id_hex="1a280972a573248a", message_id_hex="1a280972a573248b")
        self.assertEqual(
            draft_url,
            f"https://mail.google.com/mail/?authuser={cand['email']}#drafts/1a280972a573248b",
        )
        draft_url_tid = build_gmail_draft_url("r-104207023230140801", thread_id_hex="1a280972a573248a")
        self.assertEqual(
            draft_url_tid,
            f"https://mail.google.com/mail/?authuser={cand['email']}#drafts/1a280972a573248a",
        )

    def test_linkedin_native_connector_guest_and_voyager_parsers(self) -> None:
        # Board id extraction already supports LinkedIn URLs.
        self.assertEqual(
            extract_board_job_id("linkedin", "https://www.linkedin.com/jobs/view/4487808370/?trk=abc"),
            "linkedin:4487808370",
        )

        # 1. Guest Stage-1 HTML card parsing.
        guest_html = (
            '<ul><li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:4487808370">'
            '<a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/full-stack-engineer-acme-4487808370?position=1">x</a>'
            '<h3 class="base-search-card__title"> Full Stack Engineer </h3>'
            '<h4 class="base-search-card__subtitle"><a href="https://in.linkedin.com/company/acme?trk=x">Acme Tech</a></h4>'
            '<span class="job-search-card__location">Bengaluru, Karnataka, India (Remote)</span>'
            '<time datetime="2026-12-16">2 days ago</time>'
            "</div></li></ul>"
        )
        guest_jobs = parse_guest_search_html(guest_html, "LI-IN-FS", "FullStack", hours_old=168, now_epoch=1797400000.0)
        self.assertEqual(len(guest_jobs), 1)
        gj = guest_jobs[0]
        self.assertEqual(gj.site, "linkedin")
        self.assertEqual(gj.board_job_id, "linkedin:4487808370")
        self.assertEqual(gj.title, "Full Stack Engineer")
        self.assertEqual(gj.company, "Acme Tech")
        self.assertTrue(gj.is_remote)
        self.assertEqual(gj.date_posted, "2026-12-16")
        self.assertEqual(gj.job_url, "https://in.linkedin.com/jobs/view/full-stack-engineer-acme-4487808370")

        # Guest stale card is filtered by hours_old.
        stale = parse_guest_search_html(
            guest_html.replace("2026-12-16", "2026-11-01"), "LI-IN-FS", "FullStack", hours_old=48, now_epoch=1797400000.0
        )
        self.assertEqual(stale, [])

        # 2. Guest Stage-2 JSON-LD detail parsing.
        guest_detail_html = (
            '<html><script type="application/ld+json">'
            '{"@type":"JobPosting","datePosted":"2026-12-15",'
            '"description":"<p>Build React 19 and Node.js services.</p>",'
            '"experienceRequirements":{"monthsOfExperience":36},'
            '"hiringOrganization":{"name":"Acme Tech","url":"https://acme.tech"}}'
            "</script>"
            '<a class="apply-button" href="https://jobs.acme.tech/apply/123?ref=li">Apply</a></html>'
        )
        gd = parse_guest_detail_html(guest_detail_html)
        self.assertIn("React 19", gd["description"])
        self.assertEqual(gd["date_posted"], "2026-12-15")
        self.assertEqual(gd["experience_range"], "3+ years")
        self.assertEqual(gd["job_url_direct"], "https://jobs.acme.tech/apply/123")
        self.assertEqual(gd["company_url_direct"], "https://acme.tech")

        # Guest detail `<code id="applyUrl">` with LinkedIn redirect wrapper is also unpacked.
        apply_code_html = (
            '<html><div class="show-more-less-html__markup">React and Node.js</div>'
            '<code id="applyUrl" style="display:none"><!--"https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.ashbyhq.com%2Facme%2F123%3Futm%3Dli"--></code>'
            "</html>"
        )
        gd_code = parse_guest_detail_html(apply_code_html)
        self.assertEqual(gd_code["job_url_direct"], "https://jobs.ashbyhq.com/acme/123")

        # 3. Voyager Rest.li query + Stage-1 normalized JSON parsing.
        query = build_voyager_search_query("Full Stack Developer", "India", 48)
        self.assertIn("keywords:Full%20Stack%20Developer", query)
        self.assertIn("locationUnion:(seoLocation:(location:India))", query)
        self.assertIn("timePostedRange:List(r172800)", query)

        voyager_payload = {
            "elements": [
                {
                    "jobCardUnion": {
                        "jobPostingCard": {
                            "entityUrn": "urn:li:fsd_jobPostingCard:(4501822163,JOBS_SEARCH)",
                            "jobPostingUrn": "urn:li:fsd_jobPosting:4501822163",
                            "jobPostingTitle": "Frontend Engineer",
                            "primaryDescription": {"text": "Nova Labs"},
                            "secondaryDescription": {"text": "Bengaluru, Karnataka, India (Remote)"},
                            "listedAt": 1797300000000,
                            "footerItems": [],
                        }
                    }
                }
            ],
            "included": [],
        }
        voyager_jobs = parse_voyager_search_payload(
            voyager_payload, "LI-IN-FE", "Frontend", hours_old=336, now_epoch=1797400000.0
        )
        self.assertEqual(len(voyager_jobs), 1)
        vj = voyager_jobs[0]
        self.assertEqual(vj.board_job_id, "linkedin:4501822163")
        self.assertEqual(vj.title, "Frontend Engineer")
        self.assertEqual(vj.company, "Nova Labs")
        self.assertEqual(vj.location, "Bengaluru, Karnataka, India")
        self.assertTrue(vj.is_remote)
        self.assertEqual(len(vj.date_posted), 10)
        self.assertEqual(vj.job_url, "https://www.linkedin.com/jobs/view/4501822163")

        # 4. Voyager Stage-2 detail payload parsing.
        detail_payload = {
            "data": {
                "title": "Full Stack Engineer",
                "description": {"text": "Build React 19, Next.js and Node.js services. 2-4 years experience."},
                "listedAt": 1797300000000,
                "formattedLocation": "Bengaluru, Karnataka, India",
                "workplaceTypes": ["urn:li:fs_workplaceType:2"],
                "salaryInsights": {"insightExists": True, "salaryText": "₹12L - ₹18L/yr"},
                "applyMethod": {
                    "com.linkedin.voyager.jobs.OffsiteApply": {"companyApplyUrl": "https://jobs.acme.tech/apply/123"}
                },
                "companyDetails": {"company": "urn:li:fsd_company:999"},
            },
            "included": [
                {
                    "entityUrn": "urn:li:fsd_company:999",
                    "name": "Acme Tech",
                    "universalName": "acme-tech",
                    "url": "https://acme.tech",
                }
            ],
        }
        vd = parse_voyager_detail_payload(detail_payload)
        self.assertIn("React 19", vd["description"])
        self.assertTrue(vd["is_remote"])
        self.assertEqual(vd["salary_text"], "₹12L - ₹18L/yr")
        self.assertEqual(vd["job_url_direct"], "https://jobs.acme.tech/apply/123")
        self.assertEqual(vd["company"], "Acme Tech")
        self.assertEqual(vd["company_url"], "https://www.linkedin.com/company/acme-tech")
        self.assertEqual(vd["company_url_direct"], "https://acme.tech")

        # 5. Matrix: LinkedIn defaults to 28 stack-qualified cells (REM 8 + IN 8 + 4 hubs x 3),
        #    and honors explicit `--cities` filters when passed.
        li_cells = build_search_cells(RunConfig(sites=("linkedin",), market_scope="india"))
        self.assertEqual(len(li_cells), 28)
        li_all_cells = build_search_cells(RunConfig(sites=("linkedin",), market_scope="all"))
        self.assertEqual(len(li_all_cells), 43)
        self.assertTrue(all(c["site"] == "linkedin" for c in li_cells))
        self.assertTrue(all(c["fetch_description"] is False for c in li_cells))
        self.assertTrue(all(c["results_wanted"] in (150, 200, 250) for c in li_cells))
        self.assertEqual(li_cells[0]["search_pool"], "LI-REM-FS")
        self.assertTrue(li_cells[0]["linkedin_remote_only"])
        self.assertEqual(li_cells[8]["search_pool"], "LI-IN-FS")
        self.assertFalse(li_cells[8]["linkedin_remote_only"])
        self.assertEqual(li_cells[16]["search_pool"], "LI-BLR-FS")
        blr_cells = build_search_cells(RunConfig(sites=("linkedin",), location_codes=("BLR",)))
        self.assertEqual(len(blr_cells), 8)
        self.assertIn("Bengaluru", blr_cells[0]["location"])
        self.assertEqual(RunConfig().linkedin_transport, "guest")

        # 6. Cookie loading + csrf derivation + guest fallback + auto dispatch.
        with tempfile.TemporaryDirectory() as tmp:
            cookie_path = Path(tmp) / "linkedin_session.json"
            cookie_path.write_text(
                '{"li_at": "li-secret-value", "JSESSIONID": "\\"ajax:123456789\\"", "user_agent": "TestUA/1.0"}',
                encoding="utf-8",
            )
            auto_cfg = RunConfig(sites=("linkedin",), linkedin_transport="auto", linkedin_cookies_file=str(cookie_path))
            transport, cookies = resolve_linkedin_transport(auto_cfg)
            self.assertEqual(transport, "voyager")
            self.assertIsNotNone(cookies)
            headers = _voyager_headers(cookies)
            self.assertEqual(headers["csrf-token"], "ajax:123456789")
            self.assertIn('JSESSIONID="ajax:123456789"', headers["cookie"])
            self.assertEqual(headers["x-restli-protocol-version"], "2.0.0")

            guest_cfg = RunConfig(sites=("linkedin",), linkedin_transport="guest", linkedin_cookies_file=str(cookie_path))
            self.assertEqual(resolve_linkedin_transport(guest_cfg), ("guest", None))

            reset_linkedin_circuit()
            with patch("job_radar.linkedin_connector._scrape_cell_voyager", return_value=([], {})) as mock_voy:
                scrape_linkedin_cell(li_cells[0], auto_cfg)
                mock_voy.assert_called_once()
            from job_radar.linkedin_connector import close_linkedin_clients
            close_linkedin_clients()

        # 7. Circuit breaker aborts further LinkedIn cells without touching the network.
        reset_linkedin_circuit()
        self.assertFalse(is_linkedin_blocked())
        _mark_blocked("Blocked HTTP 429 — rate limited")
        try:
            jobs, errors = scrape_linkedin_cell(
                {
                    "site": "linkedin",
                    "search_pool": "LI-IN-FS",
                    "role_track": "FullStack",
                    "search_term": "Full Stack Developer",
                    "location": "India",
                    "results_wanted": 10,
                },
                RunConfig(sites=("linkedin",), linkedin_transport="guest"),
            )
            self.assertEqual(jobs, [])
            self.assertIn("429", errors["linkedin"])
        finally:
            reset_linkedin_circuit()

    def test_v2_intl_multicurrency_filters_enrichment_and_parsers(self) -> None:
        from job_radar.agency_seeder import _detect_ats_from_links
        from job_radar.enrichment import is_valid_email_syntax, parse_emails_from_html_pages, _is_ignored_email
        from job_radar.filters import extract_experience_bounds, parse_salary_to_annual_usd, classify_company_type
        from job_radar.intl_connectors import (
            parse_arbeitnow_payload,
            parse_himalayas_payload,
            parse_hn_comment,
            parse_jobicy_payload,
            parse_remotive_payload,
            parse_wwr_rss,
        )
        from job_radar.models import ContactEnrichment
        from job_radar.outreach import build_agency_pitch_draft, prepare_draft_payload

        # 1. Multi-currency USD parsing
        self.assertEqual(parse_salary_to_annual_usd("₹8 - 14 LPA")[0], "INR")
        self.assertAlmostEqual(parse_salary_to_annual_usd("£50,000 - £65,000")[2] or 0, 82550, delta=50)
        self.assertAlmostEqual(parse_salary_to_annual_usd("$50/hr")[2] or 0, 100000, delta=50)

        # 2. Experience regex fixes (reversed range & bare N+ year)
        self.assertEqual(extract_experience_bounds("Required: 5 to 4 years")[0], 4.0)
        self.assertEqual(extract_experience_bounds("Minimum 5+ year")[0], 5.0)
        self.assertEqual(evaluate_job(_make_job(description="React TypeScript 5+ year required.")).reject_reason, "REJECT_EXP_MIN_5_PLUS")

        # 3. Fuze multi-location fix & international eligibility / spam / AI-web-core
        fuze = _make_job(location="Dubai, Bengaluru, Abu Dhabi, Bengaluru (Remote)", is_remote=True)
        self.assertTrue(evaluate_job(fuze).passed)

        intl_ok = _make_job(market="intl_remote", location="Worldwide Remote", is_remote=True, title="Full-Stack AI Engineer (Next.js + RAG)", description="Build React, Next.js, TypeScript, RAG features. Async-first worldwide remote via Deel EOR.")
        r_ok = evaluate_job(intl_ok)
        self.assertTrue(r_ok.passed)
        self.assertEqual(r_ok.work_eligibility, "worldwide_remote")
        self.assertEqual(r_ok.visa_contract_type, "eor")

        intl_block = _make_job(market="intl_remote", location="Remote US", is_remote=True, description="Must be legally authorized to work in the United States. No visa sponsorship.")
        self.assertEqual(evaluate_job(intl_block).reject_reason, "REJECT_GEO_RESTRICTED")

        spam = _make_job(market="intl_remote", company="Mercor", title="AI Trainer")
        self.assertIn(evaluate_job(spam).reject_reason, ("REJECT_SPAM_REPOST_FARM", "REJECT_NON_ENGINEERING_TITLE"))

        self.assertEqual(classify_company_type("Genpact India Pvt Ltd"), "mnc")
        self.assertEqual(classify_company_type("FocusReactive", "Digital product studio for client projects"), "agency")

        # 4. Email hygiene guards (no //, no asp.net, no admissions@, no data@ false match)
        self.assertFalse(is_valid_email_syntax("//verifyjoboffer@innodata.com"))
        self.assertTrue(_is_ignored_email("admissions@trainingbasket.com"))
        self.assertTrue(_is_ignored_email("club@propsoch.com"))
        self.assertTrue(_is_ignored_email("hr@asp.net"))
        ranked = parse_emails_from_html_pages([("/careers", '<a href="mailto://bad@x.com">bad</a><a href="mailto:data@vendor.com">d</a><a href="mailto:hr@goodstudio.co">HR</a>')])
        self.assertEqual(ranked[0][0], "hr@goodstudio.co")
        self.assertTrue(all(em != "//bad@x.com" and em != "bad@x.com" for em, _, _ in ranked))

        # 5. Outreach blocks unverified guesses & agency pitch contains portfolio URL ONLY
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "t.db")
            try:
                jid = store.insert_job(
                    _make_job(board_job_id="indeed:guess1"),
                    evaluate_job(_make_job(board_job_id="indeed:guess1")),
                    ContactEnrichment(primary_email="hr@acme.com", email_source="INFERRED_MX_VALID", email_verified_status="guessed"),
                )
                blocked = prepare_draft_payload(jid, store)
                self.assertFalse(blocked["ok"])
                self.assertIn("unverified", blocked["error"].lower())
            finally:
                store.close()
        from job_radar.outreach import get_portfolio_url
        subj, pitch = build_agency_pitch_draft({"name": "FocusReactive", "why_good_fit": "Vercel partner building Next.js platforms"})
        self.assertIn("FocusReactive", subj)
        self.assertIn(get_portfolio_url(), pitch)
        self.assertNotIn("github.com", pitch)
        self.assertNotIn("linkedin.com", pitch)

        # 6. International API/RSS/HN parsers
        self.assertEqual(len(parse_himalayas_payload({"jobs": [{"title": "Full Stack Engineer", "companyName": "Acme", "applicationLink": "https://acme.com/j/1", "pubDate": 1766000000, "locationRestrictions": []}]}, "HIM")), 1)
        self.assertEqual(len(parse_jobicy_payload({"jobs": [{"id": 1, "jobTitle": "React TypeScript Developer", "companyName": "Beta", "url": "https://jobicy.com/1", "jobGeo": "Anywhere", "pubDate": "2026-12-18"}]})), 1)
        self.assertEqual(len(parse_remotive_payload({"jobs": [{"id": 2, "title": "Full Stack Node.js", "company_name": "Gamma", "url": "https://remotive.com/2", "candidate_required_location": "Worldwide", "publication_date": "2026-12-18"}]})), 1)
        self.assertEqual(len(parse_arbeitnow_payload({"data": [{"slug": "s1", "title": "TypeScript Engineer", "company_name": "Delta", "url": "https://arbeitnow.com/s1", "remote": True, "created_at": 1766000000}]})), 1)
        self.assertEqual(len(parse_wwr_rss('<rss><channel><item><title>Zeta: Full Stack Engineer</title><link>https://weworkremotely.com/j/1</link><region>Anywhere</region><pubDate>Thu, 18 Dec 2026 10:00:00 GMT</pubDate><description>React Next.js TypeScript</description></item></channel></rss>', "FullStack")), 1)
        self.assertIsNotNone(parse_hn_comment({"id": 999, "created_at": "2026-12-01T12:00:00Z", "text": "CoolCo | Full-Stack Engineer | REMOTE (Worldwide) | TypeScript, React, Next.js, Node.js https://coolco.io/jobs"}, "2026-12-01"))
        # HN header edge cases: location before role & "Company Is Hiring: Roles" format
        cortex = parse_hn_comment({"id": 1001, "created_at": "2026-12-04T12:00:00Z", "text": "CORTEX | REMOTE (UK) | Staff Engineer, Software Engineer, Product Engineer | £45k-£175k"}, "2026-12-04")
        self.assertIsNotNone(cortex)
        self.assertEqual(cortex.company, "CORTEX")
        self.assertIn("Product Engineer", cortex.title)
        self.assertIn("UK", cortex.location)
        thinkwell = parse_hn_comment({"id": 1002, "created_at": "2026-12-04T12:00:00Z", "text": "*Thinkwell Is Hiring: AI Engineers, Full-Stack Developers | Remote (US)*"}, "2026-12-04")
        self.assertIsNotNone(thinkwell)
        self.assertEqual(thinkwell.company, "Thinkwell")
        self.assertIn("AI Engineers", thinkwell.title)

        # 7. ATS link detection
        ats, slug, _ = _detect_ats_from_links('<a href="https://jobs.ashbyhq.com/monogram/123">Careers</a>')
        self.assertEqual((ats, slug), ("ashby", "monogram"))

    def test_contact_waterfall_cache_and_bounce_suppression(self) -> None:
        from job_radar.contact_waterfall import (
            WaterfallResult,
            _is_strict_hr_or_hiring_person,
            get_cached_waterfall,
            is_email_suppressed,
            record_bounced_email,
            save_cached_waterfall,
        )

        # Strict HR/hiring-lead gate blocks unrelated employees
        self.assertTrue(_is_strict_hr_or_hiring_person("Technical Recruiter", "alex@acme.ai"))
        self.assertTrue(_is_strict_hr_or_hiring_person("Co-Founder & CTO", "sam@acme.ai"))
        self.assertTrue(_is_strict_hr_or_hiring_person("", "careers@acme.ai"))
        self.assertFalse(_is_strict_hr_or_hiring_person("Account Executive", "mike@acme.ai", "sales"))
        self.assertFalse(_is_strict_hr_or_hiring_person("Marketing Manager", "priya@acme.ai", "marketing"))

        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "wf.db")
            try:
                record_bounced_email(store, "Dead@Example.com", company="Acme", reason="hard_bounce")
                self.assertTrue(is_email_suppressed(store, "dead@example.com"))
                self.assertFalse(is_email_suppressed(store, "live@example.com"))

                res = WaterfallResult(
                    provider="apollo",
                    email="hr@goodco.ai",
                    contact_name="Jane Doe",
                    contact_title="Technical Recruiter",
                    verify_status="valid",
                    freshness_note="Apollo current role | zerobounce:valid",
                )
                save_cached_waterfall(store, "goodco.ai", res)
                cached = get_cached_waterfall(store, "goodco.ai")
                self.assertIsNotNone(cached)
                self.assertEqual(cached.email, "hr@goodco.ai")
                self.assertTrue(cached.is_verified_deliverable)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
