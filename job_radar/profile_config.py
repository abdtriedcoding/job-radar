"""Dynamic candidate profile loader (keeps all personal data out of source code).

Resolution order:
1. ``JOB_RADAR_PROFILE`` environment variable (path to a JSON file).
2. ``data/profile.json`` (gitignored local user profile — recommended).
3. ``profile.local.json`` in repository root (gitignored fallback).
4. ``profile.example.json`` in repository root (safe generic defaults for fresh clones/tests).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_PROFILE_PATH = REPO_ROOT / "profile.example.json"
DEFAULT_PROFILE_PATH = REPO_ROOT / "data" / "profile.json"
LOCAL_PROFILE_PATH = REPO_ROOT / "profile.local.json"


def resolve_profile_path() -> Path:
    env_p = os.environ.get("JOB_RADAR_PROFILE", "").strip()
    if env_p:
        p = Path(env_p).expanduser()
        if p.exists():
            return p
    if DEFAULT_PROFILE_PATH.exists():
        return DEFAULT_PROFILE_PATH
    if LOCAL_PROFILE_PATH.exists():
        return LOCAL_PROFILE_PATH
    return EXAMPLE_PROFILE_PATH


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_example_profile() -> dict[str, Any]:
    if EXAMPLE_PROFILE_PATH.exists():
        return json.loads(EXAMPLE_PROFILE_PATH.read_text(encoding="utf-8"))
    return {"schema_version": 1, "candidate": {}, "resumes": {}, "email_proof": {}, "search": {}, "paths": {}}


def load_profile(path: Path | None = None) -> dict[str, Any]:
    base = load_example_profile()
    target = path or resolve_profile_path()
    if target == EXAMPLE_PROFILE_PATH or not target.exists():
        return base
    try:
        user_data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(user_data, dict):
            return _deep_merge(base, user_data)
    except (OSError, json.JSONDecodeError):
        pass
    return base


def is_profile_configured() -> bool:
    p = resolve_profile_path()
    if p == EXAMPLE_PROFILE_PATH:
        return False
    prof = load_profile(p)
    cand = prof.get("candidate") or {}
    email = str(cand.get("email") or "").strip().lower()
    return bool(cand.get("name")) and bool(email) and not email.endswith("@example.com")


def resolve_resumes_dir(profile: dict[str, Any] | None = None) -> Path:
    prof = profile or load_profile()
    raw = str((prof.get("resumes") or {}).get("directory") or "data/resumes").strip()
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (REPO_ROOT / p)


def build_answers_bank(profile: dict[str, Any] | None = None) -> list[dict[str, str]]:
    prof = profile or load_profile()
    c = prof.get("candidate") or {}
    entries = [
        ("Full Name", c.get("name")),
        ("Email", c.get("email")),
        ("Phone", c.get("phone")),
        ("Location / Timezone", c.get("location")),
        ("Total Experience", c.get("years_experience")),
        ("Notice Period", c.get("notice_period")),
        ("Work Authorization (Remote)", c.get("work_auth_remote")),
        ("Current Compensation", c.get("current_comp")),
        ("Expected Compensation", c.get("expected_comp")),
        ("International Rate / Comp", c.get("intl_rate_note")),
        ("English Proficiency", c.get("english_proficiency")),
        ("Portfolio URL", c.get("portfolio_url")),
        ("LinkedIn URL", c.get("linkedin_url")),
        ("GitHub / Flagship", c.get("github_url")),
        ("Short Intro", c.get("short_intro")),
        ("Relocation / Hybrid Answer", c.get("relocation_note")),
    ]
    return [{"label": label, "value": str(val).strip()} for label, val in entries if str(val or "").strip()]


def render_profile_markdown(profile: dict[str, Any]) -> str:
    """Render a clean human- and agent-readable ``profile.md`` from ``profile.json``."""
    c = profile.get("candidate") or {}
    s = profile.get("search") or {}
    r = profile.get("resumes") or {}
    tracks = r.get("tracks") or {}
    skills = ", ".join(s.get("core_skills") or []) or "(add your core skills)"
    roles = ", ".join(s.get("role_keywords") or []) or "(add target roles)"
    excl = ", ".join(s.get("excluded_stacks") or []) or "(none)"
    markets = ", ".join(s.get("markets") or ["intl_remote", "agency", "india_backup"])
    excl_cities = ", ".join(c.get("excluded_onsite_cities") or []) or "(none)"
    track_lines = "\n".join(f"- `{k}`: `{v}`" for k, v in tracks.items()) or "- (not configured)"
    return f"""# Candidate Profile — {c.get('name', 'Candidate')} (Canonical Single Source of Truth)

- **Name:** {c.get('name', '')}
- **Email:** `{c.get('email', '')}`
- **Phone:** `{c.get('phone', '')}`
- **Location / Timezone:** {c.get('location', '')}
- **Notice Period:** {c.get('notice_period', '')}
- **Experience:** {c.get('years_experience', '')} (integer fields: `{c.get('experience_integer', '')}`)
- **Portfolio URL (ONLY URL allowed in cold outreach):** {c.get('portfolio_url', '')}
- **LinkedIn:** {c.get('linkedin_url', '')}
- **GitHub / Flagship:** {c.get('github_url', '')}
- **English:** {c.get('english_proficiency', '')}
- **Current Comp:** {c.get('current_comp', '')}
- **Expected Comp:** {c.get('expected_comp', '')}
- **International Rate:** {c.get('intl_rate_note', '')}
- **Work Auth (Remote):** {c.get('work_auth_remote', '')}
- **Relocation:** {c.get('relocation_note', '')}

## Search & Fit Preferences
- **Target Markets:** {markets}
- **Target Roles:** {roles}
- **Core Skills:** {skills}
- **YOE Range:** {s.get('min_yoe', 0)}–{s.get('max_yoe', 4)} years
- **Excluded Stacks:** {excl}
- **Excluded Onsite Cities:** {excl_cities}

## Verified Short Intro
{c.get('short_intro', '')}

## Resume PDFs (`{r.get('directory', 'data/resumes')}`)
{track_lines}

## Outreach Guardrails
- Never invent experience, metrics, skills, salary quotes, or recruiter emails.
- Keep `portfolio_url` as the ONLY URL inside cold email bodies.
- Stage drafts only for verified non-bouncing contacts (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`, `SITE_CONTACT_EXTRACTED`).
"""
