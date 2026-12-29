# Job Radar

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](./pyproject.toml)
[![React 19](https://img.shields.io/badge/Frontend-React%2019-61DAFB.svg)](./frontend/package.json)

**Local-first, zero-API-cost, agent-native job discovery, verified-email hunting, and application tracking.**

Clone it, drop in your resume (or point your AI coding agent at `AGENTS.md`), and start running personalized job sweeps and verified cold outreach in **under a minute**.

- **100% local & private:** All resumes, profiles, SQLite databases, and tracker snapshots stay strictly in gitignored folders on your machine.
- **Zero paid APIs required:** Uses free public job feeds/APIs, 168+ Greenhouse/Lever/Ashby/Workable ATS boards, official-site deep crawling, DNS MX checks, and optional agent web search.
- **Built for both humans and AI agents:** Works directly from the CLI *and* ships with `AGENTS.md`, `CLAUDE.md`, and a portable `job-radar-daily-skill/` for Antigravity, Claude Code, Cursor, Codex, and Windsurf.

---

## 60-Second Quick Start

### Option A — Let Your AI Coding Agent Set It Up (Recommended)
1. Clone this repository:
   ```bash
   git clone https://github.com/abdtriedcoding/job-radar.git
   cd job-radar
   ```
2. Open it in your AI agent (Antigravity, Claude Code, Cursor, Codex, etc.) and say:
   > **"Read `AGENTS.md` and set up Job Radar with my resume."**
3. Provide your resume (`.pdf`, `.docx`, `.md`, or `.txt`) and answer a few short questions (name, email, location, comp floor, target roles). Your agent extracts facts without inventing anything, writes `data/profile.json`, initializes `data/jobs.db`, and launches your tracker.

### Option B — Manual CLI Setup
```bash
git clone https://github.com/abdtriedcoding/job-radar.git
cd job-radar

python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e .

# Optional: extract text from PDF resumes automatically
pip install pypdf

# Configure your profile interactively (copies resume into data/resumes/)
python -m job_radar --setup --resume ./path/to/your_resume.pdf

# Verify everything is ready
python -m job_radar --doctor

# Run your first international remote sweep
python -m job_radar --market intl --hours-old 168

# Start the live local tracker (http://127.0.0.1:8765/)
python -m job_radar.web --host 127.0.0.1 --port 8765
```

*(Prefer editing JSON directly? Run `python -m job_radar --init-profile` and edit `data/profile.json`.)*

---

## Key Features

- **Multi-Source Job Discovery:**
  - Free remote APIs & RSS: **Himalayas**, **Jobicy**, **Remotive**, **Arbeitnow**, **We Work Remotely**, **RemoteOK**, **HN "Who is Hiring" (Algolia)**
  - **168+ live public ATS boards** (Greenhouse, Lever, Ashby, Workable, SmartRecruiters) + **Wellfound Global** + **multi-country Indeed**
  - Regional backup boards (`indeed`, `glassdoor`, `naukri`, `hirist`, `instahyre`, `wellfound`)
  - Optional read-only **LinkedIn Guest Jobs** (`--with-linkedin`) and **LinkedIn Posts** (`--with-linkedin-posts`) with offline **Windows OCR** (`job_radar/image_ocr.py`) to extract recruiter emails from hiring-flyer images
- **Verified Email-First Enrichment (No Guessing):**
  - Automatic missing-domain resolution (`resolve_company_domain_deep()`) for portal-only listings
  - Official-site deep crawl (careers, team, about, contact, impressum, Cloudflare/obfuscated emails)
  - Hardened DNS MX checks (supports founder `@gmail.com`, rejects RFC 7505 Null MX, never caches transient timeouts as `False`)
  - Strict non-hiring blocklist (`sales@`, `support@`, `privacy@`, `dsar@`, `noreply@`, etc.) & permanent `bounced_emails` suppression
  - Never auto-drafts inferred `hr@` guesses (~47% bounce rate vs ~3–5% for verified contacts)
- **Boutique Software Agencies Pipeline (`Pitch Agencies` tab):**
  - Curated seed list + dynamic discovery + automatic HR/founder email hunting + personalized pitch generation
- **Modern React Tracker UI (`frontend/`):**
  - Built with React 19, TypeScript, Vite, Tailwind v4, Radix UI, and TanStack Table
  - Inline actions (`Draft`, `Apply`, `✓` Applied, `✕` Reject, `Pitched`)
  - Sortable **`Email`** status column (`Sent`, `Replied`, `Draft`, `Not sent`, `Bounced`, `No email`)
  - Dynamic **Location** filter, **Email** quick filters, hidden **MNC** toggle, and live **`w/ email · XX%`** coverage KPIs
  - Works both live (`http://127.0.0.1:8765/`) and as a single-file portable snapshot (`output/dashboard.html`)

---

## Common Commands

```bash
python -m job_radar --doctor                          # Health check
python -m job_radar --setup --resume ./cv.pdf         # Interactive setup
python -m job_radar --extract-resume ./cv.pdf         # Parse resume to JSON
python -m job_radar --market intl --hours-old 168     # Fast international remote sweep
python -m job_radar --hours-old 48                    # Full daily sweep
python -m job_radar --seed-agencies                   # Load boutique agency list
python -m job_radar --hunt-agency-contacts            # Deep-crawl agency emails
python -m job_radar --dynamic-discover                # Discover new ATS boards & agencies
python -m job_radar --export-only                     # Rebuild output/dashboard.html
python -m job_radar.web --host 127.0.0.1 --port 8765  # Start live tracker UI
python scripts/jr_status.py --json                    # One-command DB status summary
```

## Optional Enrichment API Keys (`.env`)
Job Radar works fully free with **zero API keys**. If you optionally want automated waterfall enrichment via [Apollo](https://www.apollo.io/), [Hunter](https://hunter.io/), [Prospeo](https://prospeo.io/), [ZeroBounce](https://www.zerobounce.net/), or [MillionVerifier](https://www.millionverifier.com/), copy `.env.example` to `.env` and fill in your keys, then run:
```bash
python -m job_radar --enrich-contacts --max-domains 25
```

## Repository Layout

```text
job-radar/
├── AGENTS.md                 # AI coding agent onboarding & operating guide
├── CLAUDE.md                 # Entrypoint pointing Claude Code to AGENTS.md
├── profile.example.json      # Generic candidate profile template
├── job_radar/                # Python package (scrapers, ATS, MX/email, OCR, outreach, web server)
├── frontend/                 # React 19 + TypeScript + Vite + Tailwind v4 tracker UI
├── job-radar-daily-skill/    # Portable daily automation skill & helper scripts
├── scripts/jr_status.py      # One-command database status summary
└── tests/                    # Unit test suite (unittest)
```

## Privacy & Git Safety
The following paths are gitignored by default so your personal data stays on your machine:
- `data/` (`profile.json`, `resumes/`, `jobs.db`, `linkedin_posts_profile/`, caches)
- `profile.md`, `profile.local.json`, `.env`, `runs/`, `output/`, `*.db`

## Contributing
Issues and pull requests are welcome. Run `python -m unittest discover -s tests -q` and `cd frontend && npx tsc --noEmit && npm run build` before submitting changes.

## License
MIT — see [LICENSE](./LICENSE).
