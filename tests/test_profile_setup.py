"""Tests for open-source profile loader, resume extractor, setup wizard, and doctor."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from job_radar.outreach import build_agency_pitch_draft, build_clean_email_draft, build_gmail_draft_url
from job_radar.profile_config import build_answers_bank, load_example_profile, load_profile
from job_radar.setup_wizard import extract_resume_facts, run_doctor


class TestProfileAndSetup(unittest.TestCase):
    def test_example_profile_loads_cleanly(self) -> None:
        prof = load_example_profile()
        self.assertIn("candidate", prof)
        self.assertIn("resumes", prof)
        self.assertIn("email_proof", prof)
        self.assertTrue(prof["candidate"]["email"].endswith("@example.com"))

    def test_env_profile_override_drives_outreach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "custom_profile.json"
            p.write_text(
                json.dumps(
                    {
                        "candidate": {
                            "name": "Sam Taylor",
                            "email": "sam.taylor@customdomain.dev",
                            "phone": "+44 7700 900077",
                            "city_short": "Bristol, UK",
                            "portfolio_url": "https://samtaylor.dev/",
                        },
                        "email_proof": {
                            "tracks": {
                                "FullStack": {
                                    "hook": "shipping fast web products is my focus",
                                    "background": "4 years building React and Node apps.",
                                    "connection": "Strong match for this team.",
                                }
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JOB_RADAR_PROFILE": str(p)}):
                prof = load_profile()
                self.assertEqual(prof["candidate"]["name"], "Sam Taylor")
                subj, body = build_clean_email_draft({"title": "Full Stack Engineer", "company": "Northwind"})
                self.assertIn("Sam Taylor", subj)
                self.assertIn("https://samtaylor.dev/", body)
                self.assertIn("+44 7700 900077", body)
                self.assertIn("Bristol, UK", body)

                _, ag_body = build_agency_pitch_draft({"name": "PixelCraft", "contact_name": "Dana"})
                self.assertIn("Hi Dana,", ag_body)
                self.assertIn("Sam Taylor", ag_body)
                self.assertIn("https://samtaylor.dev/", ag_body)

                url = build_gmail_draft_url("r123", thread_id_hex="abc")
                self.assertIn("authuser=sam.taylor@customdomain.dev", url)

                bank = build_answers_bank(prof)
                self.assertTrue(any(e["value"] == "sam.taylor@customdomain.dev" for e in bank))

    def test_extract_resume_txt_and_docx(self) -> None:
        sample = (
            "Jordan Lee\n"
            "jordan.lee@mydomain.io | +1 415 555 0199\n"
            "https://jordanlee.dev/ | https://github.com/jordanlee | https://www.linkedin.com/in/jordanlee\n"
            "4 years of experience building TypeScript, React, Next.js, Node.js, PostgreSQL, Docker, and RAG apps.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            txt = Path(tmp) / "resume.md"
            txt.write_text(sample, encoding="utf-8")
            res = extract_resume_facts(txt)
            self.assertTrue(res["ok"])
            self.assertEqual(res["email"], "jordan.lee@mydomain.io")
            self.assertEqual(res["portfolio_url"], "https://jordanlee.dev/")
            self.assertEqual(res["linkedin_url"], "https://www.linkedin.com/in/jordanlee")
            self.assertEqual(res["github_url"], "https://github.com/jordanlee")
            self.assertIn("TypeScript", res["detected_skills"])
            self.assertIn("PostgreSQL", res["detected_skills"])
            self.assertEqual(res["years_experience_hint"], "4")

            docx = Path(tmp) / "resume.docx"
            xml = f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>{sample}</w:t></w:r></w:p></w:body></w:document>'
            with zipfile.ZipFile(docx, "w") as zf:
                zf.writestr("word/document.xml", xml)
            res2 = extract_resume_facts(docx)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["email"], "jordan.lee@mydomain.io")
            self.assertEqual(res2["method"], "docx_stdlib")

    def test_doctor_shape(self) -> None:
        rep = run_doctor()
        self.assertIn("ok", rep)
        self.assertIn("checks", rep)
        names = {c["check"] for c in rep["checks"]}
        self.assertTrue({"python_version", "profile", "resumes", "sqlite_db", "env_file"}.issubset(names))


if __name__ == "__main__":
    unittest.main()
