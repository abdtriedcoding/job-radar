# Candidate Profile & Curation Rules Template

Do **not** commit real personal information here. Put your live profile inside gitignored **`data/profile.json`** (via `python -m job_radar --setup` or by pointing your agent at `AGENTS.md`).

The setup wizard automatically renders your local gitignored **`profile.md`** from `data/profile.json`.

## Required Fields
- **Identity:** Full name, email (used for Gmail drafts), phone number, location/timezone, notice period
- **Target Markets & Preferences:** Remote strong-currency / Boutique agencies / Regional backup / Relocation; excluded onsite cities
- **Compensation:** Current comp (optional), hard salary floor, international contractor/EOR note
- **Verified Experience & Proof Points:** Exact employers, dates, technologies, metrics (never fabricate!)
- **Portfolio URL:** Optional — if set, it is the **only** URL allowed inside cold email bodies
- **Resume PDFs (`data/resumes/`):** One PDF or per-track PDFs (`Frontend`, `Backend`, `FullStack`, `AI (FullStack)`)

## Universal Curation & Safety Rules
- **Seniority:** Filter against `search.min_yoe` / `search.max_yoe` in `data/profile.json` (allow unparsed-YOE Senior/Lead roles through to curation when appropriate; hard-reject Staff/Principal/Director/VP/Architect and explicit high YOE).
- **Wrong stacks / spam:** Reject excluded primary stacks and AI-trainer/data-annotation/repost farms (`Mercor`, `Outlier`, `Crossing Hurdles`, `Jobgether`, `Joblet`, `Crewlia`, `DataAnnotation`, `Remotasks`).
- **MNCs:** Tag `company_type='mnc'` and keep hidden by default on the dashboard (toggleable).
- **Cold email rule:** Verified non-bouncing contacts **only** (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`, `SITE_CONTACT_EXTRACTED`). Never auto-draft inferred `hr@` guesses (~47% bounce rate).
- **LinkedIn safety:** Cookie-free public logged-out `guest` mode for Jobs; strictly read-only persistent local Chromium profile (`data/linkedin_posts_profile`, gitignored) for Posts.
