---
name: job-radar-daily
description: >-
  Run the local-first Job Radar pipeline end-to-end using the user's gitignored
  `data/profile.json` and `profile.md`. Sweeps international remote APIs/RSS
  (Himalayas, Jobicy, Remotive, Arbeitnow, We Work Remotely, RemoteOK, HN Who's
  Hiring, Wellfound Global, 168+ live Greenhouse/Lever/Ashby/Workable ATS boards,
  multi-country Indeed) + optional regional boards and read-only LinkedIn Posts
  (with offline Windows OCR for hiring-flyer images), hunts verified HR/founder
  emails (domain resolution + deep crawl + parallel web search), stages
  PDF-attached Gmail drafts ONLY for verified contacts, triages replies/bounces,
  and updates the portable single-file tracker (`output/dashboard.html`) and live
  WAL server (`http://127.0.0.1:8765/`).
---

# Job Radar Daily Workflow (Open-Source, Profile-Driven)

> **First time in this repo?** Read [AGENTS.md](../AGENTS.md) and run `python -m job_radar --doctor` first. Every personal detail (name, email, phone, location, comp floor, proof points, resume PDFs) lives strictly in gitignored **`data/profile.json`** and **`profile.md`**.

## Guardrails (Never Violate)
- **Zero invented facts:** Use only `data/profile.json` / `profile.md` ([references/profile_rules.md](./references/profile_rules.md)) and verified job/web evidence. Never fabricate metrics, skills, salary quotes, or recruiter emails.
- **Verified emails only:** Stage **unsent Gmail Drafts** (`gmail mutate create-draft`) **ONLY** for verified contacts (`JD_EXTRACTED`, `SITE_HR_EXTRACTED`, `WEB_HR_FOUND`, `SITE_CONTACT_EXTRACTED`) that pass syntax, DNS MX (allowing free providers like `@gmail.com`, rejecting RFC 7505 Null MX `exchange == "."`, never caching transient timeouts as `False`), non-hiring blocklist, and `bounced_emails` checks. **NEVER** auto-draft `INFERRED_MX_VALID` pattern guesses (~47% bounce rate vs ~3–5% on verified finds).
- **Portfolio URL only in cold outreach:** When `candidate.portfolio_url` is set, include it as the **only** URL in cold email bodies.
- **Strict Non-Hiring Inbox Blocklist:** Never draft or store `sales@`, `marketing@`, `support@`, `help@`, `care@`, `service@`, `dsar@`, `privacy@`, `dataprotection@`, `dpo@`, `scamreport@`, `permit@`, `badactor@`, `suspicious@`, `nodalofficer@`, `client.services@`, `affiliates1@`, `partners@`, `cs@`, `notices@`, `advertising@`, `bd@`, `corporate@`, `surrender@`, `report@`, `cs-collections@`, `legal@`, `compliance@`, `security@`, `abuse@`, `noreply@`, `billing@`, `finance@`, `press@`, `media@`, `admin@`, `business@`.
- **Triple cross-check before sending (requires explicit user authorization):** (1) tracker row NOT already sent/pitched/bounced, (2) draft still exists in Gmail, (3) Gmail Sent folder (`in:sent to:<recipient>`) returns no match. Dedupe `1` send per unique recipient.
- **Agency hunt is mandatory:** Whenever running Pitch Agencies, run `--hunt-agency-contacts` + residual `search_web` lookup + `--import-agency-contacts` and stage verified drafts in the same run. Only agencies publishing exclusively `sales@`/support/no email remain email-less (with explanatory note).
- **Gmail CLI pacing:** Run bare `gmail` CLI commands directly from the shell (never inside Python subprocesses). Space `create-draft` calls **`7–11s`** apart (avoids HTTP 403 `Total Query Cost` quota errors); retry a single transient HTTP `502` once.
- **PowerShell 5.1 reliability:** Decode `>` redirected JSON with `utf-8-sig` then `utf-16` fallback; omit optional empty args; never embed multi-quote SQL in inline `python -c "..."` (use scratch `.py` files).
- **LinkedIn account safety:**
  - **LinkedIn Jobs (`--with-linkedin`):** cookie-free public logged-out `guest` mode only.
  - **LinkedIn Posts (`--with-linkedin-posts`):** strictly read-only persistent local Chromium profile (`data/linkedin_posts_profile`, gitignored). Never auto-like, auto-comment, auto-repost, auto-follow, or auto-DM. Includes offline native **Windows OCR** (`job_radar/image_ocr.py`) for hiring-flyer images when caption text has no email.
- **Zero paid API dependency:** Works completely free out of the box. Optional `.env` keys (Apollo, Hunter, Prospeo, ZeroBounce, MillionVerifier) unlock automated waterfall enrichment via `--enrich-contacts`.
- **UI & API invariants:** After editing `frontend/`, run `npx tsc --noEmit && npm run build`, export static HTML, restart `job_radar.web`, and verify desktop (`1440×900`) + narrow (`1100×768`) Playwright screenshots for zero overlap/overflow. `job_radar/web.py` MUST serialize `gmail_draft_id` for **both** `jobs` and `agencies`, plus `candidate` identity for compose links.
- **Privacy:** Never commit `data/`, `profile.json`, `profile.local.json`, `profile.md`, `.env`, `runs/`, `output/`, or `*.db`.

## Daily Steps

### Step 1 — Sweep (`intl` fast or full)
```bash
# Quick international remote sweep (~2–5 min):
python -m job_radar --market intl --hours-old 168

# Full sweep (intl + ATS + regional boards + optional read-only LinkedIn Posts):
python -m job_radar --hours-old 48 --with-linkedin-posts

# Dynamic open-internet discovery (ATS boards, agencies, HN/Reddit/funding RSS, dead-link cleanup):
python -m job_radar --dynamic-discover
```
- Fast LinkedIn Guest Jobs mode (page 1): `--sites linkedin --cities GUR NOI DEL REM BLR HYD PUN --queries FS FE BE AI --hours-old 168 --results-per-cell 60 --skip-mx` (customize cities/queries for your region).
- One-time LinkedIn Posts profile setup: `python -m job_radar --login-linkedin-posts`.

### Step 2 — Export Pending `status='new'` Chunks
```bash
python job-radar-daily-skill/scripts/export_pending_chunks.py --out-dir <scratch_dir>
```

### Step 3 — Batched LLM Curation (`apply` / `watch` / `discard`)
Score every `status='new'` job against `profile.md` (zero omissions) into `<scratch_dir>/decisions.json` with `score`, `track` (`FE`/`BE`/`FS`/`AI`), `company_type` (`startup`/`agency`/`mnc`/`unknown`), and `why_fits`.
```bash
python job-radar-daily-skill/scripts/commit_curation.py \
  --decisions <scratch_dir>/decisions.json \
  --manifest-out <scratch_dir>/gmail_manifest.json
```

### Step 3.5 — Verified Email-First Hunt (Before Finishing Any Run!)
1. **Clean queue first:** Archive exact already-emailed sibling rows (`SIBLING_ALREADY_EMAILED: job#<id>`) and tag obvious MNCs/banks/GCCs/IT giants `company_type='mnc'` so noise never wastes lookups.
2. **Automatic domain resolution + deep crawl:** `resolve_company_domain_deep()` is wired into `enrich_contacts()`. For missing-email active rows, run `agency_contacts.hunt_agency_contact(website=..., domain=..., max_pages=8, timeout=5.5)` across unique resolved domains (never pass `name=` kwarg; read `res.candidates` sorted by `-score`; **spot-check** resolved domains for collisions like `tachyon.com` vs `tachyontech.com`).
3. **Parallel `search_web` residual pass:** Fan out `4` parallel read/search subagents across round-robin slices of remaining unique non-MNC companies, writing separate JSON files (never concurrent SQLite writes). Merge via a single audited script (syntax + bounce blocklist + non-hiring locals + MX check).
4. **Agency contact hunt (mandatory):**
   ```bash
   python -m job_radar --seed-agencies
   python -m job_radar --hunt-agency-contacts
   python -m job_radar --import-agency-contacts <contacts.json>
   ```
5. **Optional API waterfall:** If keys exist in `.env`, run `python -m job_radar --enrich-contacts --max-domains 25`.
6. **Hard KPI:** Always report **`% Email Coverage on Active Non-MNC Queue`** and classify remaining email-less rows (`ATS-only`, `unpublished`, or `LinkedIn DM-only`).

### Step 4 — Stage Verified PDF-Attached Gmail Drafts & Paced Sending
```bash
python -m job_radar --agency-manifest <scratch_dir>/agency_manifest.json
```
- Stage every verified contact directly in Gmail with `resume_pdf` attached (`7–11s` spacing; record returned `ID=r...` immediately in `jobs.db`). Do not invent `#drafts/<hex>` URLs when no `viewUrl` is returned.
- **Paced sending (only when user authorizes):** Interleave jobs & agencies (named HR/founder → dedicated hiring inboxes → general published inboxes). Default cap `30` sends/run (higher only on explicit user drain request, e.g. `60/wave`, `8s` spacing, `60s` cooldown + bounce sweep + dashboard export between waves).
- **Hard stop rules:** Stop immediately on Gmail quota/rate-limit/sending-limit errors (`403`/`429`/`rateLimit`/`Quota exceeded`/`sending limit`) or `3` consecutive send failures. Seed individual hard bounces (`550 5.x.x`, Null MX, closed Google Group, `NXDOMAIN`) into `bounced_emails` and mark `outcome='bounced'`; ignore temporary `(Delay)` notices until permanent.
- **Post-send hygiene:** Mark sent immediately, clear `gmail_draft_id`/`gmail_draft_url`, archive sibling active rows sharing that exact `primary_email`, and verify `0` stale draft references remain whenever Gmail Drafts returns `0`.

### Step 5 — Inbox Triage, Tracker Sync & Briefing
- Paginate ALL pages of `in:inbox after:<yesterday>` plus bounce search (`from:mailer-daemon OR from:postmaster OR subject:Undeliverable OR subject:(Delivery Status Notification) OR subject:(Address not found)`). Read full plain-text bodies of human/ATS replies and stage threaded replies using Reply-To when present.
- Rebuild portable tracker: `python -m job_radar --export-only` → `output/dashboard.html`.
- Start live WAL UI when requested: `python -m job_radar.web --host 127.0.0.1 --port 8765`.
- Check DB summary anytime: `python scripts/jr_status.py --json`.
- Test runner: `python -m unittest tests.test_pipeline -q` (`pytest` is optional).
