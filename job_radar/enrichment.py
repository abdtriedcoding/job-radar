"""Hardened zero-LLM-token HR/founder email extraction, site crawler, and dnspython MX checks."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

import dns.exception
import dns.resolver
import requests
from bs4 import BeautifulSoup

from job_radar.config import CACHE_TTL_DAYS
from job_radar.models import ContactEnrichment, RawJob
from job_radar.storage import JobStore, normalize_company

EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
OBFUSCATED_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]{1,64})\s*(?:\[at\]|\(at\)|\{at\})\s*([A-Za-z0-9-]+(?:\s*(?:\[dot\]|\(dot\)|\{dot\}|\.)\s*[A-Za-z0-9-]+)*\s*(?:\[dot\]|\(dot\)|\{dot\}|\.)\s*[A-Za-z]{2,18})\b",
    re.IGNORECASE,
)
CF_EMAIL_HREF_RE = re.compile(r"/cdn-cgi/l/email-protection#([0-9a-fA-F]{4,})")
STRICT_FULL_EMAIL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,18}$")
URL_RE = re.compile(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
BARE_DOMAIN_RE = re.compile(
    r"\b([a-z0-9][a-z0-9-]{1,40}\.(?:com|ai|io|in|co|dev|tech|org|net|app|cx|uk|de|nl|eu|studio|digital))\b",
    re.IGNORECASE,
)
_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)

IGNORED_EMAIL_PREFIXES = (
    "noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster",
    "accommodations", "accomodations", "applyassistance", "disability", "accessibility",
    "employmentverifications", "verifyjoboffer", "news", "newsletter", "unsubscribe",
    "privacy", "legal", "dpo", "compliance", "grievance", "grievances", "redressal", "principalofficer", "nodal",
    "acquisitions", "acquisition", "disclosure", "responsible", "vulns", "bugbounty", "bounty",
    "trust", "safety", "ethics", "whistleblower", "dmca", "copyright", "trademark", "phishing",
    "name", "example", "firstname", "lastname", "yourname",
    "support", "pgsupport", "help", "helpdesk", "customercare", "care", "service",
    "sales", "business", "mkt", "marketing", "billing", "accounts", "finance",
    "investor", "investors", "ir", "press", "pressroom", "newsroom", "pr", "media", "editorial", "admin", "abuse", "security",
    "webmaster", "hostmaster", "feedback", "partner", "partnerships",
    "info", "hello", "contact", "contactus", "office", "enquiry", "enquiries", "inquiry", "inquiries",
    "admissions", "admission", "club", "post", "mission", "billing", "bookings",
    "events", "community", "orders", "shop", "store", "reservations", "demo", "hi", "jira",
    "appeals", "customersuccess", "travel", "chronicles", "newbiz", "euprivacy", "adsales", "gdpr", "invoices",
    "dsar", "dataprotection", "scamreport", "permit", "badactor", "suspicious", "nodalofficer",
    "client.services", "affiliates1", "affiliates", "partners", "cs", "notices", "advertising",
    "bd", "corporate", "surrender", "report", "cs-collections",
)

IGNORED_DOMAINS = {
    "example.com", "test.com", "sentry.io", "w3.org", "schema.org", "github.com", "bit.ly",
    "indeed.com", "in.indeed.com", "glassdoor.com", "glassdoor.co.in", "naukri.com",
    "linkedin.com", "greenhouse.io", "boards.greenhouse.io", "grnh.se", "lever.co",
    "jobs.lever.co", "ashbyhq.com", "jobs.ashbyhq.com", "workday.com", "myworkdayjobs.com",
    "smartrecruiters.com", "bamboohr.com", "icims.com", "wellfound.com", "angel.co",
    "instahyre.com", "cutshort.io", "hirist.com", "workable.com", "applytojob.com", "rippling.com",
    "teamtailor.com", "recruitee.com", "personio.com", "personio.de", "pinpointhq.com",
    "himalayas.app", "remotive.com", "jobicy.com", "arbeitnow.com", "weworkremotely.com",
    "ycombinator.com", "workatastartup.com",
    "darwinbox.in", "keka.com", "zohorecruit.com", "zohorecruit.in", "taleo.net",
    "successfactors.com", "avature.net", "wix.com", "wixpress.com", "wordpress.com",
    "squarespace.com", "cloudflare.com", "googleapis.com", "gstatic.com", "google.com",
    "forms.gle", "forms.cloud.microsoft", "tally.so", "typeform.com", "airtable.com", "notion.so", "notion.site",
    "mycareersfuture.gov.sg", "ad.doubleclick.net", "doubleclick.net", "reachresume.com", "jobsrmine.com",
    "calendly.com", "zoom.us", "meet.google.com", "t.co", "x.com", "twitter.com",
    "facebook.com", "instagram.com", "youtube.com", "youtu.be", "lnkd.in", "medium.com",
    "shine.com", "foundit.in", "monsterindia.com", "iimjobs.com", "tray.io", "google.io",
    "zapier.com", "make.com", "apollo.io", "lusha.com", "wa.me", "t.me", "linktr.ee",
    "tinyurl.com", "rebrand.ly", "ow.ly", "goo.gl", "carrd.co", "webflow.io",
    "vercel.app", "netlify.app", "herokuapp.com", "github.io",
    "godaddy.com", "sedo.com", "hugedomains.com", "afternic.com",
    "dover.com", "freshteam.com", "vimeo.com", "loom.com", "dropbox.com",
    "drive.google.com", "docs.google.com", "canva.com", "figma.com", "miro.com",
    "atlassian.net", "slack.com", "discord.gg", "discord.com", "amazon.jobs",
    "pypl.com", "oraclecloud.com", "myworkdaysite.com", "breezy.hr", "jazzhr.com",
    "jobvite.com", "paylocity.com",
    # Tech framework/runtime tokens mistakenly matched by BARE_DOMAIN_RE
    "socket.io", "three.js", "next.js", "react.js", "node.js", "vue.js", "express.js",
    "nest.js", "nuxt.js", "asp.net", "vb.net", "dot.net", "ember.js", "alpine.js",
    "backbone.js", "chart.js", "d3.js", "bun.sh", "deno.land", "deno.com", "htmx.org",
    "vite.dev", "prisma.io", "shadcn.com", "tailwind.com", "python.org", "ruby.org",
}

FREE_EMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
    "proton.me", "protonmail.com", "icloud.com", "rediffmail.com",
}

ENTERPRISE_SKIP_CRAWL_DOMAINS = {
    "amazon.com", "adobe.com", "cisco.com", "ibm.com", "capgemini.com", "accenture.com",
    "cognizant.com", "optum.com", "ebay.com", "intel.com", "paypal.com", "paypay-corp.co.jp",
    "stryker.com", "tesco.com", "swiggy.in", "nttdata.com", "evalueserve.com", "nielseniq.com",
    "infosys.com", "tcs.com", "wipro.com", "hcltech.com", "techmahindra.com", "walmart.com",
    "target.com", "flipkart.com", "meesho.com", "zomato.com", "phonepe.com",
    "sap.com", "wexinc.com", "aexp.com", "americanexpress.com", "goguardian.com", "unclesamtours.com",
}

INFER_ALIASES = ("hr", "talent", "recruiting", "jobs", "careers")

# Exact local-part tokens (prevents "ta" matching "data@" or "hr" matching "chris@").
_HR_LOCAL_EXACT = {
    "hr", "hrd", "hrteam", "hrindia", "hrglobal", "people", "peopleops",
    "talent", "talentacquisition", "recruiting", "recruitment", "recruiter",
    "hiring", "ta", "founders", "founder", "cto", "engineering",
}
_CAREERS_LOCAL_EXACT = {"careers", "career", "jobs", "job", "workwithus", "joinus", "join"}
_HR_CONTEXT_RE = re.compile(
    r"\b(hr|human\s+resource|talent|recruit|hiring|people\s+ops|apply|resume|cv|founder|co-?founder|cto|head\s+of\s+eng)\b",
    re.IGNORECASE,
)
_PARKING_SIGNATURES = (
    "domain is for sale", "buy this domain", "sedo", "hugedomains", "afternic",
    "godaddy", "dan.com", "is parked free", "domain marketplace",
)

CRAWL_PATHS = (
    "/careers", "/jobs", "/join-us", "/team", "/about", "/about-us",
    "/contact", "/contact-us", "/", "/privacy", "/legal",
    "/security", "/.well-known/security.txt", "/impressum",
)

DOMAIN_FALLBACK_TLDS = (".com", ".ai", ".io", ".dev", ".co", ".in", ".app")


def _decode_cfemail(hex_str: str) -> str:
    """Decode Cloudflare's hex-XOR `data-cfemail` obfuscated email strings."""
    try:
        raw = bytes.fromhex(hex_str.strip())
    except ValueError:
        return ""
    if len(raw) < 2:
        return ""
    key = raw[0]
    try:
        decoded = bytes(b ^ key for b in raw[1:]).decode("utf-8", errors="ignore").strip().lower()
    except Exception:
        return ""
    return decoded if is_valid_email_syntax(decoded) else ""


def _iter_obfuscated_emails(text: str) -> list[tuple[str, str]]:
    """Return `(email, context_snippet)` pairs from `[at]`/`(at)` and `[dot]`/`(dot)` text."""
    if not text:
        return []
    out: list[tuple[str, str]] = []
    for m in OBFUSCATED_EMAIL_RE.finditer(text):
        local = m.group(1).strip().lower()
        dom = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", m.group(2), flags=re.IGNORECASE)
        dom = re.sub(r"\s*\.\s*", ".", dom).strip().lower().rstrip(".")
        addr = f"{local}@{dom}"
        if is_valid_email_syntax(addr):
            start = max(0, m.start() - 60)
            end = min(len(text), m.end() + 40)
            out.append((addr, text[start:end]))
    return out


def _clean_domain(host: str) -> str:
    host = (host or "").strip().lower()
    if host.startswith("www."):
        host = host[4:]
    return host.split(":")[0].rstrip(".")


def _is_usable_company_domain(domain: str) -> bool:
    if not domain or "." not in domain:
        return False
    if domain in IGNORED_DOMAINS or domain in FREE_EMAIL_DOMAINS:
        return False
    return not any(domain.endswith(f".{bad}") for bad in IGNORED_DOMAINS)


def is_valid_email_syntax(em: str) -> bool:
    clean = (em or "").strip().lower().rstrip(".")
    if not clean or "//" in clean or "%" in clean or " " in clean:
        return False
    return bool(STRICT_FULL_EMAIL_RE.match(clean))


_IGNORED_LOCAL_TOKENS = {
    "support", "helpdesk", "customercare", "pgsupport", "noreply",
    "donotreply", "postmaster", "webmaster", "hostmaster", "billing",
    "abuse", "unsubscribe", "jira",
}


def _is_ignored_email(em: str) -> bool:
    clean = (em or "").strip().lower().rstrip(".")
    if not is_valid_email_syntax(clean):
        return True
    local, domain = clean.rsplit("@", 1)
    # Match exact prefix or any unambiguous desk/support token ("ds.support", not "hrishikesh")
    local_parts = [p for p in re.split(r"[._+-]", local) if p]
    local_head = local_parts[0] if local_parts else local
    if local in IGNORED_EMAIL_PREFIXES or local_head in IGNORED_EMAIL_PREFIXES:
        return True
    if any(tok in _IGNORED_LOCAL_TOKENS for tok in local_parts):
        return True
    if any(p in local for p in ("noreply", "no-reply", "donotreply", "verifyjoboffer", "accommodations", "accomodations", "applyassistance", "employmentverification", "unsubscribe")):
        return True
    if domain in IGNORED_DOMAINS or any(domain.endswith(f".{bad}") for bad in IGNORED_DOMAINS):
        return True
    if domain.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg", ".js", ".css", ".woff", ".woff2")):
        return True
    if "@careers." in clean:
        return True
    return False


def _local_matches_hr_exact(local: str) -> bool:
    norm = re.sub(r"[^a-z]", "", local.lower())
    if norm in _HR_LOCAL_EXACT:
        return True
    parts = [p for p in re.split(r"[^a-z]+", local.lower()) if p]
    return any(p in _HR_LOCAL_EXACT for p in parts)


def _local_matches_careers_exact(local: str) -> bool:
    norm = re.sub(r"[^a-z]", "", local.lower())
    if norm in _CAREERS_LOCAL_EXACT:
        return True
    parts = [p for p in re.split(r"[^a-z]+", local.lower()) if p]
    return any(p in _CAREERS_LOCAL_EXACT for p in parts)


def score_email_candidate(email: str, context: str = "", page_path: str = "") -> tuple[int, str]:
    """Score a valid non-ignored email strictly HR/founder-first using word-boundary cues."""
    em = email.strip().lower()
    local = em.split("@", 1)[0]

    if _local_matches_hr_exact(local):
        return 120, "HR / Hiring Inbox"
    if _HR_CONTEXT_RE.search(context or ""):
        return 100, "HR / Hiring Contact"
    if _local_matches_careers_exact(local):
        return 85, "Careers Inbox"
    if page_path in ("/careers", "/jobs", "/join-us", "/team"):
        return 60, f"Careers/Team Contact ({page_path})"
    return 25, "Company Contact"


def rank_hr_emails(candidates: list[tuple[str, str, str]]) -> list[tuple[str, int, str]]:
    """Dedupe `(email, context, page_path)` triples and sort strictly HR-first."""
    best_by_email: dict[str, tuple[int, str]] = {}
    for raw_email, ctx, path in candidates:
        em = raw_email.strip().lower().rstrip(".")
        if _is_ignored_email(em):
            continue
        sc, label = score_email_candidate(em, ctx, path)
        prev = best_by_email.get(em)
        if prev is None or sc > prev[0]:
            best_by_email[em] = (sc, label)
    ranked = [(em, sc, lbl) for em, (sc, lbl) in best_by_email.items()]
    ranked.sort(key=lambda x: (-x[1], x[0]))
    return ranked


def extract_valid_emails(job: RawJob) -> list[str]:
    """Extract and sanitize candidate HR/contact emails from board fields and JD text."""
    raw_pairs: list[tuple[str, str, str]] = []
    for em in job.emails_from_board:
        raw_pairs.append((em, "board field hr", "board"))

    desc = job.description or ""
    for m in EMAIL_RE.finditer(desc):
        start = max(0, m.start() - 60)
        end = min(len(desc), m.end() + 40)
        raw_pairs.append((m.group(1), desc[start:end], "jd"))
    for addr, ctx in _iter_obfuscated_emails(desc):
        raw_pairs.append((addr, ctx, "jd"))

    ranked = rank_hr_emails(raw_pairs)
    return [em for em, _, _ in ranked]


def resolve_mx_records(
    domain: str,
    store: JobStore | None = None,
    mem_cache: dict[str, tuple[bool, list[str]]] | None = None,
) -> tuple[bool, list[str]]:
    """Lookup MX records for a domain via dnspython, with TTL memory + SQLite cache.

    - Recognizes free email providers (e.g. gmail.com) for founder/startup hiring emails.
    - Never caches transient DNS timeouts / NoNameservers failures as permanent MX=False.
    """
    dom = _clean_domain(domain)
    if not dom or dom in IGNORED_DOMAINS:
        return False, []
    if dom not in FREE_EMAIL_DOMAINS and not _is_usable_company_domain(dom):
        return False, []
    if mem_cache is not None and dom in mem_cache:
        return mem_cache[dom]
    if store is not None:
        cached = store.get_cached_mx(dom, max_age_days=CACHE_TTL_DAYS)
        if cached is not None:
            if mem_cache is not None:
                mem_cache[dom] = cached
            return cached

    mx_hosts: list[str] = []
    valid = False
    transient = False
    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = 3.5
        resolver.timeout = 2.0
        answers = resolver.resolve(dom, "MX")
        # Ignore RFC 7505 Null MX records (exchange == ".") which mean "does not receive email"
        mx_hosts = sorted({str(rdata.exchange).rstrip(".") for rdata in answers if str(rdata.exchange).rstrip(".")})
        valid = bool(mx_hosts)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.YXDOMAIN):
        valid = False
        mx_hosts = []
    except (dns.exception.DNSException, OSError):
        valid = False
        mx_hosts = []
        transient = True

    if not transient:
        if store is not None:
            store.save_cached_mx(dom, valid, mx_hosts)
        if mem_cache is not None:
            mem_cache[dom] = (valid, mx_hosts)
    return valid, mx_hosts


def infer_company_domain(job: RawJob, extracted_emails: list[str]) -> str:
    """Find the most reliable non-ATS company domain from emails, direct URLs, or JD text."""
    for em in extracted_emails:
        dom = _clean_domain(em.rsplit("@", 1)[1])
        if _is_usable_company_domain(dom):
            return dom

    for url in (job.company_url_direct, job.job_url_direct):
        if url:
            dom = _clean_domain(urlparse(url).netloc)
            if _is_usable_company_domain(dom):
                return dom

    desc = job.description or ""
    for host in URL_RE.findall(desc):
        dom = _clean_domain(host)
        if _is_usable_company_domain(dom):
            return dom

    for host in BARE_DOMAIN_RE.findall(desc):
        dom = _clean_domain(host)
        if _is_usable_company_domain(dom):
            return dom

    return ""


def _extract_ats_company_token(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower()
    if host.endswith((".keka.com", ".zohorecruit.com", ".zohorecruit.in", ".darwinbox.in", ".myworkdayjobs.com")):
        sub = host.split(".")[0]
        if sub and sub not in ("www", "jobs", "careers", "lighthouse", "apply"):
            return re.sub(r"[^a-z0-9]", "", sub)
    if "greenhouse.io" in host or "lever.co" in host or "ashbyhq.com" in host:
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            return re.sub(r"[^a-z0-9]", "", parts[0].lower())
    return ""


def _default_session() -> requests.Session:
    sess = requests.Session()
    sess.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return sess


def verify_live_company_site(
    domain: str,
    company: str,
    session: requests.Session | None = None,
    timeout: float = 3.0,
) -> bool:
    tokens = [w for w in normalize_company(company).split() if len(w) >= 3]
    if not tokens:
        return False
    lead_token = tokens[0]
    sess = session or _default_session()
    try:
        resp = sess.get(f"https://{domain}", timeout=timeout, allow_redirects=True)
    except requests.RequestException:
        return False
    if resp.status_code != 200 or not resp.text:
        return False
    low_html = resp.text[:35000].lower()
    if any(sig in low_html for sig in _PARKING_SIGNATURES):
        return False
    soup = BeautifulSoup(low_html, "html.parser")
    title = soup.title.string.lower() if soup.title and soup.title.string else ""
    h1 = " ".join(h.get_text(" ", strip=True).lower() for h in soup.find_all("h1")[:2])
    return lead_token in title or lead_token in h1 or lead_token in low_html[:8000]


def resolve_company_domain_deep(
    company: str,
    *,
    wellfound_company_url: str = "",
    job_url_direct: str = "",
    store: JobStore | None = None,
    session: requests.Session | None = None,
    mem_cache: dict[str, tuple[bool, list[str]]] | None = None,
) -> str:
    """Resolve missing startup/company domain strictly via Wellfound SSR or live-title-verified `.com`."""
    sess = session or _default_session()

    if wellfound_company_url and "wellfound.com/company/" in wellfound_company_url:
        try:
            resp = sess.get(wellfound_company_url, timeout=8.0)
            if resp.status_code == 200:
                m = _NEXT_DATA_RE.search(resp.text)
                if m:
                    for url_val in re.findall(r'"(?:companyUrl|websiteUrl)"\s*:\s*"(https?://[^"]+)"', m.group(1)):
                        dom = _clean_domain(urlparse(url_val).netloc)
                        if _is_usable_company_domain(dom):
                            return dom
        except requests.RequestException:
            pass

    # Strip noisy portal suffixes and skip anonymous placeholders before probing TLDs
    clean_co = re.sub(r"\s*\(linkedin(?:\s+post)?\)\s*$", "", company or "", flags=re.IGNORECASE).strip()
    if clean_co.lower() in {"unknown", "confidential", "stealth", "remote", "hiring", "company", "n/a", ""}:
        return ""

    # Check ATS slug + normalized company name (also try multi-word hyphenated / first-word for startup names)
    slugs: list[str] = []
    ats_tok = _extract_ats_company_token(job_url_direct)
    if ats_tok and len(ats_tok) >= 3:
        slugs.append(ats_tok)
    comp_norm = re.sub(r"[^a-z0-9]", "", normalize_company(clean_co))
    if comp_norm and len(comp_norm) >= 4 and comp_norm not in slugs:
        slugs.append(comp_norm)

    for slug in slugs[:2]:
        for tld in DOMAIN_FALLBACK_TLDS:
            cand = f"{slug}{tld}"
            if not _is_usable_company_domain(cand):
                continue
            mx_ok, _ = resolve_mx_records(cand, store=store, mem_cache=mem_cache)
            if mx_ok and verify_live_company_site(cand, clean_co, session=sess):
                return cand
    return ""


def parse_emails_from_html_pages(pages: list[tuple[str, str]]) -> list[tuple[str, int, str]]:
    """Pure offline HTML email+context extractor with strict EMAIL_RE sanitization on mailto:."""
    candidates: list[tuple[str, str, str]] = []
    for path, html in pages:
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "")
            if href.lower().startswith("mailto:"):
                raw_addr = unquote(href[7:].split("?", 1)[0]).strip().lstrip("/")
                if not is_valid_email_syntax(raw_addr):
                    continue
                ctx_el = a.parent or a
                ctx = ctx_el.get_text(" ", strip=True)[:120]
                candidates.append((raw_addr, ctx, path))
            else:
                cf_m = CF_EMAIL_HREF_RE.search(href)
                if cf_m:
                    decoded = _decode_cfemail(cf_m.group(1))
                    if decoded:
                        ctx_el = a.parent or a
                        candidates.append((decoded, ctx_el.get_text(" ", strip=True)[:120], path))

        for el in soup.find_all(attrs={"data-cfemail": True}):
            decoded = _decode_cfemail(str(el.get("data-cfemail") or ""))
            if decoded:
                ctx_el = el.parent or el
                candidates.append((decoded, ctx_el.get_text(" ", strip=True)[:120], path))

        text = soup.get_text(" ", strip=True)
        for m in EMAIL_RE.finditer(text):
            addr = m.group(1)
            if not is_valid_email_syntax(addr):
                continue
            start = max(0, m.start() - 60)
            end = min(len(text), m.end() + 40)
            candidates.append((addr, text[start:end], path))
        for addr, ctx in _iter_obfuscated_emails(text):
            candidates.append((addr, ctx, path))
    return rank_hr_emails(candidates)


def crawl_domain_for_hr_emails(
    domain: str,
    store: JobStore | None = None,
    session: requests.Session | None = None,
    timeout: float = 4.5,
) -> tuple[list[str], str, str]:
    """Fetch public company pages (TTL-cached in SQLite) to extract real HR/hiring emails."""
    dom = _clean_domain(domain)
    if not dom or not _is_usable_company_domain(dom) or dom in ENTERPRISE_SKIP_CRAWL_DOMAINS:
        return [], "", ""

    if store is not None:
        cached = store.get_cached_site_emails(dom, max_age_days=CACHE_TTL_DAYS)
        if cached is not None:
            return cached

    sess = session or _default_session()
    collected_pages: list[tuple[str, str]] = []
    ranked: list[tuple[str, int, str]] = []

    consecutive_errors = 0
    for path in CRAWL_PATHS:
        url = f"https://{dom}{path if path != '/' else ''}"
        try:
            resp = sess.get(url, timeout=timeout, allow_redirects=True)
            consecutive_errors = 0
        except requests.RequestException:
            consecutive_errors += 1
            if consecutive_errors >= 2:
                break
            continue
        ct = (resp.headers.get("Content-Type") or "text/html").lower()
        if resp.status_code != 200 or ("text/html" not in ct and "text/plain" not in ct):
            continue
        collected_pages.append((path, resp.text[:150_000]))
        ranked = parse_emails_from_html_pages(collected_pages)
        if ranked and ranked[0][1] >= 120:
            break

    dom_stem = dom.split(".")[0]
    emails = [
        em for em, _, _ in ranked
        if em.rsplit("@", 1)[1] == dom
        or (len(dom_stem) >= 4 and dom_stem in em.rsplit("@", 1)[1])
    ]
    ranked = [r for r in ranked if r[0] in emails]
    best_email = emails[0] if emails else ""
    best_ctx = ranked[0][2] if ranked else ""

    if store is not None:
        store.save_cached_site_emails(dom, emails, best_email, best_ctx)
    return emails, best_email, best_ctx


def enrich_contacts(
    job: RawJob,
    store: JobStore | None = None,
    mem_cache: dict[str, tuple[bool, list[str]]] | None = None,
    skip_mx: bool = False,
    crawl_site: bool = False,
) -> ContactEnrichment:
    """Extract verified JD/site emails. Inferred guesses are marked `guessed` (never auto-drafted)."""
    emails = extract_valid_emails(job)
    domain = infer_company_domain(job, emails)

    # Resolve missing domain automatically on LinkedIn/Instahyre/Indeed/Naukri/Wellfound when crawling
    if not domain and crawl_site and not skip_mx and (job.company or "").strip():
        domain = resolve_company_domain_deep(
            job.company,
            wellfound_company_url=getattr(job, "company_url", "") or "",
            job_url_direct=job.job_url_direct or "",
            store=store,
            mem_cache=mem_cache,
        )

    mx_valid = False
    mx_records: list[str] = []
    if not skip_mx:
        check_dom = domain or (emails[0].rsplit("@", 1)[1] if emails else "")
        if check_dom:
            mx_valid, mx_records = resolve_mx_records(check_dom, store=store, mem_cache=mem_cache)

    if emails:
        return ContactEnrichment(
            primary_email=emails[0],
            all_emails=emails,
            email_source="JD_EXTRACTED",
            company_domain=domain or emails[0].rsplit("@", 1)[1],
            mx_valid=mx_valid,
            mx_records=mx_records,
            inferred_candidates=[],
            contact_context="JD Extracted",
            email_verified_status="verified",
        )

    if crawl_site and domain and domain not in ENTERPRISE_SKIP_CRAWL_DOMAINS:
        site_emails, best_site_email, best_ctx = crawl_domain_for_hr_emails(domain, store=store)
        if best_site_email:
            return ContactEnrichment(
                primary_email=best_site_email,
                all_emails=site_emails,
                email_source="SITE_HR_EXTRACTED",
                company_domain=domain,
                mx_valid=mx_valid,
                mx_records=mx_records,
                inferred_candidates=[],
                contact_context=best_ctx,
                email_verified_status="verified",
            )

    # Keep inferred candidates strictly as manual hints — NEVER marked verified, NEVER auto-drafted.
    if domain and domain not in ENTERPRISE_SKIP_CRAWL_DOMAINS and (mx_valid or skip_mx):
        candidates = [f"{alias}@{domain}" for alias in INFER_ALIASES]
        return ContactEnrichment(
            primary_email="",
            all_emails=[],
            email_source="INFERRED_MX_VALID" if mx_valid else "INFERRED_UNVERIFIED",
            company_domain=domain,
            mx_valid=mx_valid,
            mx_records=mx_records,
            inferred_candidates=candidates,
            contact_context="Hint only (unverified — do not auto-draft)",
            email_verified_status="guessed",
        )

    return ContactEnrichment(
        primary_email="",
        all_emails=[],
        email_source="NONE",
        company_domain=domain,
        mx_valid=mx_valid,
        mx_records=mx_records,
        inferred_candidates=[],
        contact_context="",
        email_verified_status="none",
    )
