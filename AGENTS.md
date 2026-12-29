# AGENTS.md — Job Radar Setup & Operating Guide

If a user pointed you at this repository and asked you to **"set up Job Radar"** or **"help me hunt jobs with this repo"**, follow this exact onboarding flow. It is designed so a new user can go from a fresh clone to a running, personalized job tracker in **~60 seconds** with **zero paid APIs**.

---

## Step 1 — Run `--doctor` (Install Only What's Missing)

Check the environment first (works on Windows, macOS, and Linux):

```bash
python -m job_radar --doctor
```

If dependencies are missing, create a virtual environment and install them:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e .
# Optional (for automatic PDF text extraction during onboarding):
pip install pypdf
# Optional (only if using --with-linkedin or --with-linkedin-posts):
playwright install chromium
```

Re-run `python -m job_radar --doctor` to inspect `profile`, `resumes`, and `sqlite_db`.

---

## Step 2 — Collect the User's Documents & Profile (Ask Only What's Needed)

**Never fabricate** experience, metrics, skills, salary expectations, portfolio links, or recruiter emails.

1. **Ask the user for their resume file(s)** (`.pdf`, `.docx`, `.md`, or `.txt` — one resume is enough to start, or separate Frontend / Backend / FullStack PDFs).
2. **Extract facts from their resume:**
   - Run `python -m job_radar --extract-resume <path>` (reads `.txt`/`.md`/`.docx` natively, and `.pdf` via `pypdf` or `pdftotext`).
   - If the PDF parser isn't installed, read the PDF directly with your own file-reading tool.
3. **Ask the user ONLY for missing details** (one concise message, never a wall of questions):
   - **Full name, email** (used for Gmail drafts), and **phone number**
   - **Location & timezone** + **notice period** (e.g., Immediate / 30 days)
   - **Target markets & role types** (Remote strong-currency / Boutique agencies / Local market / Relocation?)
   - **Target comp / salary floor** (and currency)
   - **Core skills & excluded stacks/cities** (e.g., "no PHP", "exclude onsite NYC")
   - **Portfolio URL** *(optional — if provided, it is the ONLY URL placed inside cold email bodies)*
   - **Optional:** LinkedIn URL, GitHub / flagship project URL, and 1–2 verified proof-point metrics
4. **Save the user's profile locally (gitignored!):**
   - Write their verified answers JSON (matching `profile.example.json` schema) to a temporary file, then run:
     ```bash
     python -m job_radar --setup --from-json <answers.json> --resume <path/to/resume.pdf>
     ```
   - This writes **`data/profile.json`** (gitignored), **`profile.md`** (gitignored), copies resumes to **`data/resumes/`** (gitignored), and initializes **`data/jobs.db`** (WAL mode).
   - **Never commit** `data/`, `profile.json`, `profile.local.json`, `profile.md`, `.env`, or `*.db`!

---

## Step 3 — First Job Sweep & Verified Email Hunt

Once `--doctor` reports `ok: true`:

```bash
# Quick international remote sweep (~2-5 min, zero API keys):
python -m job_radar --market intl --hours-old 168

# Or full sweep (intl remote + ATS boards + regional boards):
python -m job_radar --hours-old 48

# Seed & deep-crawl boutique software agencies for published emails:
python -m job_radar --seed-agencies
python -m job_radar --hunt-agency-contacts

# Export standalone portable tracker (output/dashboard.html):
python -m job_radar --export-only

# Start live local tracker UI (http://127.0.0.1:8765/):
python -m job_radar.web --host 127.0.0.1 --port 8765
```

For daily curation, email enrichment, Gmail draft staging, paced sending, and inbox triage, follow **`job-radar-daily-skill/SKILL.md`**.

---

## Core Guardrails (Always Enforce)

1. **Zero invented facts:** Every skill, metric, employer, salary floor, and email in outreach must come strictly from `data/profile.json` / `profile.md` / verified job sources.
2. **Email-first, never guess:** Only stage drafts for **verified** emails (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`, `SITE_CONTACT_EXTRACTED`) that pass syntax, DNS MX (excluding RFC 7505 Null MX), non-hiring blocklist, and `bounced_emails` checks. **Never** auto-draft `INFERRED_MX_VALID` pattern guesses (~47% bounce rate vs ~3–5% on verified finds).
3. **Portfolio URL only in cold emails:** Keep `candidate.portfolio_url` as the only URL in cold email bodies to minimize spam filtering and redirect rewriting.
4. **Triple cross-check before sending:** (1) tracker row not already sent/pitched, (2) Gmail draft still exists, (3) Gmail Sent folder has no match. Never auto-send without explicit user authorization.
5. **Account safety:**
   - `--with-linkedin`: cookie-free public logged-out guest mode only.
   - `--with-linkedin-posts`: strictly read-only persistent local profile (`data/linkedin_posts_profile`, gitignored). Never auto-like, auto-comment, auto-follow, or auto-DM. Includes native offline **Windows OCR** (`job_radar/image_ocr.py`) for recruiter flyer images on Windows.
6. **Zero paid API requirement:** Works 100% free out of the box (public ATS JSON APIs, RSS, HN Algolia, official-site crawling, built-in agent web search). Optional `.env` keys (Apollo, Hunter, Prospeo, ZeroBounce, MillionVerifier) enable automated enrichment in `contact_waterfall.py` if supplied.
7. **Privacy first:** All personal data (`data/`, `profile.md`, `profile.local.json`, `output/`, `runs/`, `.env`, `*.db`) is gitignored. Never commit user resumes or credentials.

---

## Architecture Quick Map

- `job_radar/profile_config.py` — Dynamic profile loader (`JOB_RADAR_PROFILE` → `data/profile.json` → `profile.local.json` → `profile.example.json`)
- `job_radar/setup_wizard.py` — `--setup`, `--init-profile`, `--extract-resume`, `--doctor`
- `job_radar/enrichment.py` — JD extraction, automatic `resolve_company_domain_deep()`, hardened MX (free providers OK, Null MX rejected, no timeout poisoning), non-hiring blocklist
- `job_radar/agency_contacts.py` — Official-site deep crawler (careers/team/contact/impressum + Cloudflare/obfuscated decoding)
- `job_radar/image_ocr.py` — Offline native Windows OCR for LinkedIn hiring-flyer images
- `job_radar/outreach.py` — Profile-driven cold email, agency pitch, follow-up, and LinkedIn DM builders
- `job_radar/web.py` — Local WAL HTTP API (`127.0.0.1:8765`) + single-file HTML exporter (`output/dashboard.html`)
- `frontend/` — React 19 + TypeScript + Vite + Tailwind v4 + TanStack Table UI (run `npx tsc --noEmit && npm run build` to sync `job_radar/templates/dashboard.html`)
- `job-radar-daily-skill/` — Portable daily automation skill (`SKILL.md` + helper scripts)

## Tests

```bash
python -m unittest tests.test_pipeline -q
# Frontend type-check & build:
cd frontend && npx tsc --noEmit && npm run build
```
