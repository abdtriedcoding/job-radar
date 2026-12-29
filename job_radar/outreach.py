"""Resume PDF mapping, profile-driven cold-email/agency-pitch builders, and safe manifest staging.

All candidate details (name, email, phone, location, portfolio URL, proof points,
and resume PDF filenames) are loaded dynamically from ``job_radar.profile_config``
so zero personal information is hardcoded in source code.

Note: Gmail OAuth proxies inject credentials ONLY into bare `gmail` shell commands,
never into Python subprocesses. Accordingly, this module NEVER invokes
`subprocess.run(["gmail", ...])`; instead it emits strict JSON manifests for verified
contacts (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`, `SITE_CONTACT_EXTRACTED`) only.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from job_radar.enrichment import is_valid_email_syntax
from job_radar.profile_config import build_answers_bank, load_profile, resolve_resumes_dir
from job_radar.storage import JobStore, ist_now_date

VERIFIED_EMAIL_SOURCES = frozenset({"JD_EXTRACTED", "SITE_HR_EXTRACTED", "WEB_HR_FOUND", "SITE_CONTACT_EXTRACTED"})
AGENCY_VERIFIED_EMAIL_SOURCES = VERIFIED_EMAIL_SOURCES


def _active_profile() -> dict[str, Any]:
    return load_profile()


def get_resumes_dir() -> Path:
    return resolve_resumes_dir(_active_profile())


def get_portfolio_url() -> str:
    return str((_active_profile().get("candidate") or {}).get("portfolio_url") or "").strip()


def get_candidate_identity() -> dict[str, str]:
    c = _active_profile().get("candidate") or {}
    return {
        "name": str(c.get("name") or "Candidate").strip(),
        "email": str(c.get("email") or "").strip(),
        "phone": str(c.get("phone") or "").strip(),
        "city_short": str(c.get("city_short") or c.get("location") or "").strip(),
        "portfolio_url": str(c.get("portfolio_url") or "").strip(),
    }


def get_answers_bank() -> list[dict[str, str]]:
    return build_answers_bank(_active_profile())


def get_resume_pdf_map() -> dict[str, Path]:
    prof = _active_profile()
    rdir = resolve_resumes_dir(prof)
    tracks = (prof.get("resumes") or {}).get("tracks") or {}
    default_file = tracks.get("FullStack") or next(iter(tracks.values()), "resume.pdf")
    return {
        "Frontend": rdir / str(tracks.get("Frontend") or default_file),
        "Backend": rdir / str(tracks.get("Backend") or default_file),
        "FullStack": rdir / str(tracks.get("FullStack") or default_file),
        "AI (FullStack)": rdir / str(tracks.get("AI (FullStack)") or default_file),
    }


# Dynamic module-level compatibility accessors (refreshed via helper calls at runtime)
RESUMES_DIR = get_resumes_dir()
PORTFOLIO_URL = get_portfolio_url()
RESUME_PDF_MAP: dict[str, Path] = get_resume_pdf_map()
ANSWERS_BANK: list[dict[str, str]] = get_answers_bank()


def normalize_resume_track(variant: str = "", title: str = "", role_track: str = "") -> str:
    """Normalize legacy/batch track names (`FE`, `FS`, `BE`, `AI`) into canonical labels."""
    raw = (variant or "").strip().lower()
    if raw in ("fe", "frontend", "ui"):
        return "Frontend"
    if raw in ("be", "backend", "api"):
        return "Backend"
    if raw in ("ai", "ai (fullstack)", "applied ai", "genai"):
        return "AI (FullStack)"
    if raw in ("fs", "fullstack", "full stack", "full-stack"):
        return "FullStack"

    rt = (role_track or "").strip().lower()
    if "frontend" in rt:
        return "Frontend"
    if "backend" in rt:
        return "Backend"
    if "ai" in rt:
        return "AI (FullStack)"

    t = (title or "").lower()
    if any(k in t for k in ("applied ai", "agentic", "llm", "genai", "gen ai", "rag", "ai engineer")):
        return "AI (FullStack)"
    if any(k in t for k in ("frontend", "front-end", "front end", "react", "next.js", "ui ")):
        if not any(b in t for b in ("full stack", "fullstack", "full-stack", "node", "backend")):
            return "Frontend"
    if any(k in t for k in ("backend", "back-end", "back end", "node.js", "nodejs", "nestjs")):
        if not any(f in t for f in ("full stack", "fullstack", "full-stack", "react", "frontend")):
            return "Backend"
    return "FullStack"


def get_resume_pdf_path(variant: str = "", title: str = "", role_track: str = "") -> Path:
    track = normalize_resume_track(variant, title, role_track)
    return get_resume_pdf_map()[track]


def sanitize_cli_subject(text: str) -> str:
    """Avoid Windows cmd.exe special-character & CP1252 mojibake pitfalls (`%`, `"`, `&`, `|`, `<`, `>`, dashes)."""
    cleaned = (text or "").replace("\u2014", "-").replace("\u2013", "-").replace("\u2212", "-")
    cleaned = cleaned.replace('"', "'").replace("%", "pct")
    cleaned = re.sub(r"[&|<>]+", " - ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _track_email_copy(track: str, *, international: bool = False) -> tuple[str, str, str]:
    _ = international
    proof = (_active_profile().get("email_proof") or {})
    tracks = proof.get("tracks") or {}
    t_cfg = tracks.get(track) or tracks.get("FullStack") or {}
    hook = str(t_cfg.get("hook") or "building reliable products end to end is exactly what I enjoy most")
    background = str(t_cfg.get("background") or "I've shipped production web applications end to end — frontend, APIs, and databases.")
    connection = str(t_cfg.get("connection") or "I think this role maps cleanly to the kind of engineering work I've been doing.")
    return hook, background, connection


def _signature(cand: dict[str, str], include_city: bool = True) -> str:
    parts = [cand["name"]]
    if include_city and cand["city_short"]:
        parts.append(cand["city_short"])
    if cand["phone"]:
        parts.append(cand["phone"])
    return "\n".join(parts)


def build_clean_email_draft(row: dict[str, Any]) -> tuple[str, str]:
    """Generate concise cold outreach email for a posted role (verified facts + portfolio URL only)."""
    prof = _active_profile()
    cand = get_candidate_identity()
    proof = prof.get("email_proof") or {}
    title = str(row.get("title") or "Software Engineer").strip()
    company = str(row.get("company") or "your team").strip()
    market = str(row.get("market") or "india_backup").strip()
    is_intl = market in ("intl_remote", "agency")
    track = normalize_resume_track(
        str(row.get("resume_variant") or ""),
        title,
        str(row.get("role_track") or ""),
    )
    hook, background, connection = _track_email_copy(track, international=is_intl)

    personal_hook = str(row.get("personal_hook") or "").strip()
    if personal_hook:
        opening_line = f"I came across the {title} opening at {company} — {personal_hook.rstrip('.')}."
    else:
        opening_line = f"I came across the {title} opening at {company} — {hook}."

    subject = sanitize_cli_subject(f"Application - {title} | {cand['name']}")
    loc_line = (
        (str(proof.get("intl_availability_line") or "").strip() + "\n\n")
        if is_intl and proof.get("intl_availability_line")
        else ""
    )
    closing = str(
        proof.get("intl_closing")
        if is_intl
        else proof.get("local_closing")
        or "I've attached my resume. Happy to connect if there's a fit."
    ).strip()
    portfolio_line = f"More about me: {cand['portfolio_url']}\n\n" if cand["portfolio_url"] else ""
    body = (
        f"Hi {company} Hiring Team,\n\n"
        f"{opening_line}\n\n"
        f"{loc_line}"
        f"{background}\n\n"
        f"{connection}\n\n"
        f"{portfolio_line}"
        f"{closing}\n\n"
        f"{_signature(cand, include_city=True)}"
    )
    return subject, body


def build_clean_email_html(row: dict[str, Any]) -> str:
    """Responsive HTML mirror of :func:`build_clean_email_draft`."""
    prof = _active_profile()
    bold_phrases = list((prof.get("email_proof") or {}).get("bold_phrases") or ["available immediately"])
    _subj, plain = build_clean_email_draft(row)
    paras = [p.strip() for p in re.split(r"\n{2,}", plain) if p.strip()]
    html_paras: list[str] = []
    for p in paras:
        esc = html.escape(p).replace("\n", "<br/>")
        for phrase in bold_phrases:
            if phrase:
                esc = esc.replace(html.escape(str(phrase)), f"<strong>{html.escape(str(phrase))}</strong>")
        html_paras.append(f'<p style="margin: 0 0 12px 0;">{esc}</p>')
    return (
        '<div style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; line-height: 1.55; color: #111827;">'
        + "".join(html_paras)
        + "</div>"
    )


def build_agency_pitch_draft(agency: dict[str, Any]) -> tuple[str, str]:
    """Cold-email-writer pitch for boutique software agencies (no posted role needed)."""
    prof = _active_profile()
    cand = get_candidate_identity()
    proof = prof.get("email_proof") or {}
    name = str(agency.get("name") or "your team").strip()
    contact_name = str(agency.get("contact_name") or "").strip()
    greeting_name = contact_name.split()[0] if contact_name else f"{name} Team"
    why_fit = str(agency.get("why_good_fit") or "").strip()
    if why_fit:
        hook = f"I spent some time looking at {name} — {why_fit.rstrip('.')}. That mirrors the client-delivery work I enjoy most."
    else:
        hook = str(proof.get("agency_intro_hook") or "I came across {name} while looking for small product studios shipping modern web apps.").format(name=name)

    subject = sanitize_cli_subject(f"Quick intro — {cand['name']} ({name})")
    portfolio_line = f"More about me: {cand['portfolio_url']}\n\n" if cand["portfolio_url"] else ""
    avail = str(proof.get("agency_availability_line") or "").strip()
    bg = str(proof.get("agency_background") or "").strip()
    ask = str(proof.get("agency_ask") or "").strip()
    closing = str(proof.get("agency_closing") or "I've attached my resume. Happy to hop on a quick intro call if helpful.").strip()
    sections = [f"Hi {greeting_name},", hook]
    for block in (avail, bg, ask):
        if block:
            sections.append(block)
    if portfolio_line:
        sections.append(f"More about me: {cand['portfolio_url']}")
    sections.append(closing)
    sections.append(_signature(cand, include_city=True))
    return subject, "\n\n".join(sections)


def build_followup_draft(
    record: dict[str, Any],
    *,
    is_agency: bool = False,
    touch: int = 1,
) -> tuple[str, str]:
    """Generate polite Day 4 (touch=1) or Day 10 (touch=2) follow-up email (portfolio URL only)."""
    prof = _active_profile()
    cand = get_candidate_identity()
    proof = prof.get("email_proof") or {}
    name = str((record.get("name") if is_agency else record.get("company")) or "your team").strip()
    title = str(record.get("title") or "Software Engineer").strip()
    contact_name = str(record.get("contact_name") or "").strip()
    greeting = contact_name.split()[0] if contact_name else f"{name} Team"
    orig_subj = str(
        (record.get("pitch_subject") if is_agency else record.get("email_subject"))
        or (f"Quick intro - {cand['name']} ({name})" if is_agency else f"Application - {title} | {cand['name']}")
    ).strip()
    subject = sanitize_cli_subject(orig_subj if orig_subj.lower().startswith("re:") else f"Re: {orig_subj}")

    if is_agency:
        if touch <= 1:
            t1 = str(proof.get("followup_agency_t1") or "Still happy to help {name} with full-stack engineering builds.").format(name=name)
            msg = f"Just bumping this quickly in case it got buried during a busy client week.\n\n{t1}"
        else:
            msg = str(proof.get("followup_agency_t2") or "Final quick note from me — feel free to keep my details handy.").format(name=name)
    else:
        if touch <= 1:
            msg = str(proof.get("followup_job_t1") or "Just following up briefly on my application for the {title} role at {name}.").format(title=title, name=name)
        else:
            msg = str(proof.get("followup_job_t2") or "One last quick check-in on the {title} opening at {name}.").format(title=title, name=name)

    portfolio_line = f"More about me: {cand['portfolio_url']}\n\n" if cand["portfolio_url"] else ""
    body = (
        f"Hi {greeting},\n\n"
        f"{msg}\n\n"
        f"{portfolio_line}"
        "Best,\n"
        f"{_signature(cand, include_city=False)}"
    )
    return subject, body


def build_followup_html(
    record: dict[str, Any],
    *,
    is_agency: bool = False,
    touch: int = 1,
) -> str:
    _, plain = build_followup_draft(record, is_agency=is_agency, touch=touch)
    paras = [p.strip() for p in re.split(r"\n{2,}", plain) if p.strip()]
    html_paras = [
        f'<p style="margin: 0 0 12px 0;">{html.escape(p).replace(chr(10), "<br/>")}</p>'
        for p in paras
    ]
    return (
        '<div style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; line-height: 1.55; color: #111827;">'
        + "".join(html_paras)
        + "</div>"
    )


def build_linkedin_dm_note(record: dict[str, Any], *, is_agency: bool = False) -> str:
    """Concise <=280-char LinkedIn connection/DM note for same-day multi-channel outreach."""
    prof = _active_profile()
    proof = prof.get("email_proof") or {}
    name = str((record.get("name") if is_agency else record.get("company")) or "your team").strip()
    contact_name = str(record.get("contact_name") or "").strip()
    first = contact_name.split()[0] if contact_name else "there"
    if is_agency:
        tpl = str(proof.get("dm_agency_note") or "Hi {first} - emailed {name} a quick intro. Open to connecting?")
        note = tpl.format(first=first, name=name)
    else:
        title = str(record.get("title") or "Engineer").strip()[:36].strip()
        tpl = str(proof.get("dm_job_note") or "Hi {first} - applied for {title} at {name}. Would love to connect!")
        note = tpl.format(first=first, title=title, name=name)
    return note[:280]


def build_agency_pitch_html(agency: dict[str, Any]) -> str:
    _, plain = build_agency_pitch_draft(agency)
    paras = [p.strip() for p in re.split(r"\n{2,}", plain) if p.strip()]
    html_paras = [
        f'<p style="margin: 0 0 12px 0;">{html.escape(p).replace(chr(10), "<br/>")}</p>'
        for p in paras
    ]
    return (
        '<div style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; line-height: 1.55; color: #111827;">'
        + "".join(html_paras)
        + "</div>"
    )


def default_followup_date(days: int = 4) -> str:
    base = datetime.strptime(ist_now_date(), "%Y-%m-%d").date()
    return (base + timedelta(days=days)).strftime("%Y-%m-%d")


def build_gmail_draft_url(
    draft_id: str,
    thread_id_hex: str = "",
    message_id_hex: str = "",
    auth_user: str = "",
) -> str:
    """Fallback Gmail Web UI URL builder when the API returns no `viewUrl`."""
    user = (auth_user or get_candidate_identity().get("email") or "").strip()
    auth_q = f"authuser={user}" if user else ""
    base = f"https://mail.google.com/mail/?{auth_q}" if auth_q else "https://mail.google.com/mail/"
    did = (draft_id or "").strip()
    tid = (thread_id_hex or "").strip()
    mid = (message_id_hex or "").strip()
    if mid:
        return f"{base}#drafts/{mid}"
    if tid:
        return f"{base}#drafts/{tid}"
    if did:
        return f"{base}#drafts"
    return ""


def prepare_draft_payload(job_id: int, store: JobStore) -> dict[str, Any]:
    """Validate eligibility and build an unsent draft manifest entry (NO subprocess calls)."""
    row = store.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return {"id": job_id, "ok": False, "error": "Job ID not found"}
    row_dict = dict(row)
    email = (row_dict.get("primary_email") or "").strip().lower()
    email_src = (row_dict.get("email_source") or "NONE").strip()
    if not email or not is_valid_email_syntax(email):
        return {"id": job_id, "ok": False, "error": "No valid recipient email"}
    if email_src not in VERIFIED_EMAIL_SOURCES:
        return {
            "id": job_id,
            "ok": False,
            "error": f"Blocked unverified email source '{email_src}' (~47% bounce rate on guesses). Verify contact first.",
        }
    if (row_dict.get("outcome") or "").strip() == "bounced":
        return {"id": job_id, "ok": False, "error": "Recipient previously bounced"}
    if (row_dict.get("gmail_draft_id") or "").strip():
        return {"id": job_id, "ok": True, "skipped": "already_staged", "gmail_draft_id": row_dict["gmail_draft_id"]}

    track = normalize_resume_track(
        str(row_dict.get("resume_variant") or ""),
        str(row_dict.get("title") or ""),
        str(row_dict.get("role_track") or ""),
    )
    pdf_path = get_resume_pdf_path(track)
    if not pdf_path.exists():
        return {"id": job_id, "ok": False, "error": f"Missing resume PDF: {pdf_path}"}

    subj, clean_body = build_clean_email_draft(row_dict)
    html_body = build_clean_email_html(row_dict)
    return {
        "id": job_id,
        "ok": True,
        "to": email,
        "email_source": email_src,
        "subject": subj,
        "body_text": clean_body,
        "body_html": html_body,
        "resume_pdf": str(pdf_path),
        "track": track,
        "instruction": "Stage via bare `gmail mutate create-draft` command (never inside Python subprocess).",
    }


def stage_gmail_draft(
    job_id: int,
    store: JobStore,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fail-closed wrapper returning validated manifest payload (never runs `gmail` subprocess)."""
    payload = prepare_draft_payload(job_id, store)
    if not payload.get("ok") or payload.get("skipped") or dry_run:
        return payload
    return {
        **payload,
        "dry_run": True,
        "staged": False,
        "error": "Direct subprocess staging disabled for OAuth safety. Use the emitted manifest with bare `gmail mutate create-draft`.",
    }
