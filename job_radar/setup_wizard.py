"""Plug-and-play onboarding, resume extraction, and health diagnostics for Job Radar.

Supports BOTH human interactive setup and non-interactive AI-agent setup:
- ``python -m job_radar --doctor``
- ``python -m job_radar --init-profile``
- ``python -m job_radar --extract-resume path/to/resume.pdf``
- ``python -m job_radar --setup`` (interactive)
- ``python -m job_radar --setup --from-json answers.json --resume path/to/resume.pdf`` (agent mode)
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from job_radar.config import DATA_DIR, DB_PATH
from job_radar.profile_config import (
    DEFAULT_PROFILE_PATH,
    REPO_ROOT,
    _deep_merge,
    is_profile_configured,
    load_example_profile,
    load_profile,
    render_profile_markdown,
    resolve_profile_path,
    resolve_resumes_dir,
)
from job_radar.storage import JobStore

_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_PHONE_RE = re.compile(r"(\+?\d[\d\s().-]{7,18}\d)")
_URL_RE = re.compile(r"(https?://[^\s<>\"')]+)", re.IGNORECASE)
_YOE_RE = re.compile(r"\b(\d+(?:\.\d+)?)\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:experience|exp|commercial|building)", re.I)

_SKILL_TOKENS = (
    "TypeScript", "JavaScript", "Python", "Go", "Rust", "Java", "C#", "SQL",
    "React", "Next.js", "Vue", "Angular", "Svelte", "Node.js", "NestJS", "Express",
    "FastAPI", "Django", "Flask", "GraphQL", "REST", "PostgreSQL", "MySQL", "MongoDB",
    "Redis", "Prisma", "Drizzle", "Docker", "Kubernetes", "AWS", "GCP", "Azure",
    "Tailwind", "Playwright", "Jest", "Vitest", "OpenAI", "LangChain", "RAG", "LLM",
    "Convex", "Supabase", "Firebase", "Stripe", "Clerk", "Vercel", "Terraform",
)


def _read_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        texts = [el.text for el in root.iter() if el.text]
        return " ".join(texts)
    except Exception:  # noqa: BLE001
        return ""


def _read_pdf_text(path: Path) -> tuple[str, str]:
    """Return (text, method_or_error)."""
    # 1. Try pypdf / PyPDF2 if installed
    for mod in ("pypdf", "PyPDF2"):
        if importlib.util.find_spec(mod):
            try:
                m = __import__(mod)
                reader = m.PdfReader(str(path))
                pages = [(pg.extract_text() or "") for pg in reader.pages]
                txt = "\n".join(pages).strip()
                if txt:
                    return txt, mod
            except Exception as exc:  # noqa: BLE001
                return "", f"{mod}_error:{type(exc).__name__}"
    # 2. Try pdftotext CLI if present
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(
                ["pdftotext", str(path), "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip(), "pdftotext"
        except Exception:  # noqa: BLE001
            pass
    return "", "pdf_parser_missing"


def extract_resume_facts(resume_path: Path) -> dict[str, Any]:
    """Extract contact hints, URLs, skills, and raw text from PDF/DOCX/MD/TXT resume."""
    path = resume_path.expanduser().resolve()
    if not path.exists():
        return {"ok": False, "error": f"Resume file not found: {path}"}

    ext = path.suffix.lower()
    method = "text"
    raw_text = ""
    if ext in (".txt", ".md", ".markdown"):
        raw_text = path.read_text(encoding="utf-8", errors="replace")
    elif ext == ".docx":
        method = "docx_stdlib"
        raw_text = _read_docx_text(path)
    elif ext == ".pdf":
        raw_text, method = _read_pdf_text(path)
        if not raw_text:
            return {
                "ok": False,
                "path": str(path),
                "error": (
                    "Could not extract text from PDF automatically (no pypdf/pdftotext installed). "
                    "If using an AI agent, read the PDF directly with your file-reading tool, "
                    "or run `pip install pypdf` / export a .txt or .docx copy."
                ),
                "method": method,
            }
    else:
        return {"ok": False, "error": f"Unsupported file extension '{ext}' (use .pdf, .docx, .md, or .txt)"}

    emails = _EMAIL_RE.findall(raw_text)
    phones = [p.strip() for p in _PHONE_RE.findall(raw_text) if len(re.sub(r"\D", "", p)) >= 9]
    urls = [u.rstrip(".,;:") for u in _URL_RE.findall(raw_text)]

    linkedin = next((u for u in urls if "linkedin.com/in/" in u.lower()), "")
    github = next((u for u in urls if "github.com/" in u.lower()), "")
    portfolio = next(
        (
            u for u in urls
            if "linkedin.com" not in u.lower()
            and "github.com" not in u.lower()
            and "mailto:" not in u.lower()
            and "schemas." not in u.lower()
        ),
        "",
    )
    skills = [
        sk for sk in _SKILL_TOKENS
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(sk)}(?![A-Za-z0-9])", raw_text, re.IGNORECASE)
    ]
    yoe_m = _YOE_RE.search(raw_text)
    first_line = next((ln.strip() for ln in raw_text.splitlines() if ln.strip() and len(ln.strip()) <= 60), "")

    return {
        "ok": True,
        "path": str(path),
        "method": method,
        "name_hint": first_line if "@" not in first_line and not any(ch.isdigit() for ch in first_line) else "",
        "email": emails[0] if emails else "",
        "phone": phones[0] if phones else "",
        "linkedin_url": linkedin,
        "github_url": github,
        "portfolio_url": portfolio,
        "years_experience_hint": yoe_m.group(1) if yoe_m else "",
        "detected_skills": skills,
        "text_preview": raw_text[:2500],
    }


def _copy_resume_to_store(resume_path: Path, resumes_dir: Path) -> str:
    resumes_dir.mkdir(parents=True, exist_ok=True)
    dest = resumes_dir / resume_path.name
    if resume_path.resolve() != dest.resolve():
        shutil.copy2(resume_path, dest)
    return dest.name


def _write_profile_files(profile: dict[str, Any], target_path: Path = DEFAULT_PROFILE_PATH) -> dict[str, str]:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path = REPO_ROOT / "profile.md"
    md_path.write_text(render_profile_markdown(profile), encoding="utf-8")
    resumes_dir = resolve_resumes_dir(profile)
    resumes_dir.mkdir(parents=True, exist_ok=True)
    store = JobStore(DB_PATH)
    store.close()
    return {
        "profile_json": str(target_path),
        "profile_md": str(md_path),
        "resumes_dir": str(resumes_dir),
        "db_path": str(DB_PATH),
    }


def init_profile_from_example(overwrite: bool = False) -> dict[str, Any]:
    """Create starter ``data/profile.json``, ``data/resumes/``, and ``profile.md``."""
    if DEFAULT_PROFILE_PATH.exists() and not overwrite:
        return {
            "ok": True,
            "already_exists": True,
            "profile_json": str(DEFAULT_PROFILE_PATH),
            "message": "data/profile.json already exists. Edit it or run --setup to update.",
        }
    prof = load_example_profile()
    paths = _write_profile_files(prof)
    return {"ok": True, "already_exists": False, **paths}


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{label}{suffix}: ").strip()
    except EOFError:
        return default
    return val or default


def run_setup_wizard(
    *,
    from_json: Path | None = None,
    resume_path: Path | None = None,
    non_interactive: bool = False,
) -> dict[str, Any]:
    """Configure ``data/profile.json`` + ``profile.md`` + ``data/jobs.db`` interactively or via JSON."""
    base = load_profile() if resolve_profile_path() != (REPO_ROOT / "profile.example.json") else load_example_profile()
    extracted: dict[str, Any] = {}
    if resume_path:
        extracted = extract_resume_facts(resume_path)
        if not extracted.get("ok"):
            print(f"[note] Resume text extraction skipped: {extracted.get('error')}")

    if from_json:
        override = json.loads(from_json.read_text(encoding="utf-8-sig"))
        profile = _deep_merge(base, override)
    elif non_interactive:
        profile = base
    else:
        print("\n=== Job Radar — 60-Second Setup ===")
        print("Press Enter to keep the [default]. Nothing is sent or uploaded anywhere.\n")
        c = profile_c = dict(base.get("candidate") or {})
        s = dict(base.get("search") or {})
        profile_c["name"] = _prompt("Your name", extracted.get("name_hint") or str(c.get("name") or ""))
        profile_c["email"] = _prompt("Your email (used for Gmail drafts)", extracted.get("email") or str(c.get("email") or ""))
        profile_c["phone"] = _prompt("Phone number", extracted.get("phone") or str(c.get("phone") or ""))
        profile_c["location"] = _prompt("Location / timezone", str(c.get("location") or ""))
        profile_c["city_short"] = _prompt("Short city signature (e.g. London, UK)", str(c.get("city_short") or profile_c["location"].split("—")[0].strip()))
        profile_c["years_experience"] = _prompt("Years of experience", str(extracted.get("years_experience_hint") or c.get("years_experience") or ""))
        profile_c["notice_period"] = _prompt("Notice period", str(c.get("notice_period") or "Immediate / 0 days"))
        profile_c["expected_comp"] = _prompt("Expected salary / comp floor", str(c.get("expected_comp") or ""))
        profile_c["portfolio_url"] = _prompt("Portfolio URL (ONLY URL in cold emails)", extracted.get("portfolio_url") or str(c.get("portfolio_url") or ""))
        profile_c["linkedin_url"] = _prompt("LinkedIn URL", extracted.get("linkedin_url") or str(c.get("linkedin_url") or ""))
        profile_c["github_url"] = _prompt("GitHub / flagship project URL", extracted.get("github_url") or str(c.get("github_url") or ""))
        profile_c["short_intro"] = _prompt("1-2 sentence verified intro", str(c.get("short_intro") or ""))
        skills_default = ", ".join(extracted.get("detected_skills") or s.get("core_skills") or [])
        skills_raw = _prompt("Core skills (comma-separated)", skills_default)
        s["core_skills"] = [x.strip() for x in skills_raw.split(",") if x.strip()]
        roles_raw = _prompt("Target role keywords (comma-separated)", ", ".join(s.get("role_keywords") or []))
        s["role_keywords"] = [x.strip() for x in roles_raw.split(",") if x.strip()]
        excl_raw = _prompt("Excluded stacks (comma-separated)", ", ".join(s.get("excluded_stacks") or []))
        s["excluded_stacks"] = [x.strip() for x in excl_raw.split(",") if x.strip()]
        profile = _deep_merge(base, {"candidate": profile_c, "search": s})

    # If a resume file was provided, copy it into resumes dir and map tracks when missing
    if resume_path and resume_path.expanduser().exists():
        resumes_dir = resolve_resumes_dir(profile)
        fname = _copy_resume_to_store(resume_path.expanduser(), resumes_dir)
        tracks = dict((profile.get("resumes") or {}).get("tracks") or {})
        if not from_json:
            for k in ("Frontend", "Backend", "FullStack", "AI (FullStack)"):
                tracks[k] = fname
        else:
            for k, v in list(tracks.items()):
                if not v or not (resumes_dir / v).exists():
                    tracks[k] = fname
        profile.setdefault("resumes", {})["tracks"] = tracks

    paths = _write_profile_files(profile)
    return {
        "ok": True,
        "configured": is_profile_configured(),
        "resume_extracted": bool(extracted.get("ok")),
        **paths,
    }


def run_doctor() -> dict[str, Any]:
    """Run a fast 1-second setup check and print actionable fixes."""
    checks: list[dict[str, Any]] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append({
        "check": "python_version",
        "ok": py_ok,
        "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "fix": "" if py_ok else "Install Python 3.11+ and recreate .venv.",
    })

    for mod, pkg in (
        ("requests", "requests"),
        ("bs4", "beautifulsoup4"),
        ("dns", "dnspython"),
        ("pandas", "pandas"),
        ("jobspy", "python-jobspy"),
        ("playwright", "playwright"),
    ):
        found = importlib.util.find_spec(mod) is not None
        checks.append({
            "check": f"pkg:{pkg}",
            "ok": found,
            "detail": "installed" if found else "missing",
            "fix": "" if found else f"pip install -e . (missing {pkg})",
        })

    prof_path = resolve_profile_path()
    prof_ok = is_profile_configured()
    prof = load_profile(prof_path)
    checks.append({
        "check": "profile",
        "ok": prof_ok,
        "detail": str(prof_path),
        "fix": "" if prof_ok else "Run `python -m job_radar --setup` (or point your agent to AGENTS.md).",
    })

    resumes_dir = resolve_resumes_dir(prof)
    tracks = (prof.get("resumes") or {}).get("tracks") or {}
    existing_pdfs = [
        name for name in sorted(set(tracks.values()))
        if name and (resumes_dir / name).exists()
    ]
    missing_pdfs = [
        name for name in sorted(set(tracks.values()))
        if name and not (resumes_dir / name).exists()
    ]
    checks.append({
        "check": "resumes",
        "ok": bool(existing_pdfs) and not missing_pdfs,
        "detail": f"{len(existing_pdfs)} found, {len(missing_pdfs)} missing in {resumes_dir}",
        "fix": "" if (existing_pdfs and not missing_pdfs) else f"Add resume PDF(s) to {resumes_dir}: {missing_pdfs}",
    })

    db_ok = DB_PATH.exists()
    db_detail = "not initialized yet"
    if db_ok:
        try:
            st = JobStore(DB_PATH)
            mode = st.conn.execute("PRAGMA journal_mode").fetchone()[0]
            jobs_n = st.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            ag_n = st.conn.execute("SELECT COUNT(*) FROM agencies").fetchone()[0]
            st.close()
            db_detail = f"WAL={mode}, jobs={jobs_n}, agencies={ag_n}"
        except Exception as exc:  # noqa: BLE001
            db_ok = False
            db_detail = f"error: {exc}"
    checks.append({
        "check": "sqlite_db",
        "ok": db_ok,
        "detail": db_detail,
        "fix": "" if db_ok else "Run `python -m job_radar --setup` or `--seed-agencies` to initialize data/jobs.db.",
    })

    has_env = (REPO_ROOT / ".env").exists()
    checks.append({
        "check": "env_file",
        "ok": True,
        "detail": ".env present (optional API keys)" if has_env else "no .env (zero-API free mode active)",
        "fix": "",
    })

    all_ok = all(c["ok"] for c in checks)
    return {"ok": all_ok, "checks": checks}
