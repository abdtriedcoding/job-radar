"""Zero-LLM-token market-aware deterministic filtering, classification, and pre-scoring."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from job_radar.config import (
    FX_TO_USD,
    INDIA_SALARY_FLOOR_INR,
    INTL_SANITY_FLOOR_USD,
    MNC_BLOCKLIST_NAMES,
    REPOST_SPAM_COMPANIES,
    STRONG_CURRENCIES,
)
from job_radar.models import FilterResult, RawJob

SENIOR_HARD_TITLE_RE = re.compile(
    r"\b(staff|principal|manager|director|head|architect|vp|vice president|"
    r"(?:sde|software\s+(?:development\s+)?engineer)[\s-]*(?:3|iii|4|iv|5|v)|"
    r"engineering\s*manager|cto|chief\s+technology)\b",
    re.IGNORECASE,
)

SENIOR_FLEX_TITLE_RE = re.compile(
    r"\b(sr\.?|senior|lead|tech\s*lead|team\s*lead)\b",
    re.IGNORECASE,
)

ENTRY_EXCLUDE_RE = re.compile(
    r"\b(intern|internship|fresher|trainee|apprentice|part[\s-]*time|unpaid|co-?op)\b",
    re.IGNORECASE,
)

NON_ENG_TITLE_RE = re.compile(
    r"\b(sales|marketing|hr|human resources|recruiter|talent acquisition|finance|accountant|"
    r"business development|bde|bda|content writer|graphic designer|ui/ux designer|product designer|"
    r"customer support|technical support|telecaller|operations|scrum master|project manager|product manager|"
    r"ai\s*trainer|data\s*labeler|annotation|annotator|prompt\s*evaluator)\b",
    re.IGNORECASE,
)

WRONG_STACK_TITLE_RE = re.compile(
    r"(?<![a-z0-9])(java|spring\s*boot|\.net|asp\.net|c#|php|laravel|symfony|ruby|rails|golang|rust|"
    r"sap|abap|salesforce|apex|shopify|wordpress|drupal|magento|qa|sdet|manual\s*test|"
    r"automation\s*test|in\s+test|test\s+engineer|devops|sre|site\s*reliability|data\s*engineer|data\s*analyst|"
    r"data\s*scientist|data\s*science|machine\s*learning|ml\s*engineer|mlops|nlp\s*research|"
    r"computer\s*vision|cuda|power\s*bi|tableau|flutter|react\s*native|android|ios|swift|kotlin|"
    r"embedded|firmware|c\+\+|blockchain|solidity|web3|unity|unreal|angular(?:\s+developer|\s+engineer)?)(?![a-z0-9])",
    re.IGNORECASE,
)

CORE_STACK_TITLE_RE = re.compile(
    r"\b(react(?!\s+native)|next\.?js|typescript|node\.?js|nestjs|express|mern|full[\s-]*stack|"
    r"frontend|front[\s-]*end|backend|back[\s-]*end|product\s+engineer|founding\s+engineer)\b",
    re.IGNORECASE,
)

AI_TITLE_RE = re.compile(
    r"\b(ai|llm|genai|gen\s*ai|generative\s*ai|rag|agentic|applied\s*ai)\b",
    re.IGNORECASE,
)

TARGET_INDIA_CITIES_RE = re.compile(
    r"\b(bengaluru|bangalore|hyderabad|secunderabad|pune|delhi|new delhi|gurugram|gurgaon|"
    r"noida|greater noida|faridabad|chennai)\b",
    re.IGNORECASE,
)

EXCLUDED_INDIA_CITIES_RE = re.compile(
    r"\b(mumbai|navi mumbai|thane|kolkata|ahmedabad|surat|jaipur|indore|chandigarh|kochi|cochin|"
    r"coimbatore|nagpur|bhubaneswar|thiruvananthapuram|trivandrum|vadodara|lucknow)\b",
    re.IGNORECASE,
)

FOREIGN_COUNTRY_RE = re.compile(
    r"\b(united states|usa|u\.s\.|u\.s\.a\.|canada|united kingdom|uk|england|scotland|london|manchester|"
    r"germany|berlin|munich|hamburg|frankfurt|netherlands|amsterdam|rotterdam|utrecht|eindhoven|"
    r"australia|sydney|melbourne|brisbane|perth|singapore|dubai|uae|united arab emirates|abu dhabi|"
    r"ireland|dublin|france|paris|switzerland|zurich|sweden|stockholm|norway|denmark|copenhagen|"
    r"poland|warsaw|krakow|estonia|tallinn|finland|spain|portugal|new zealand|saudi|qatar|japan|tokyo|"
    r"emea|europe|european union|eu|americas|north america|apac|latam|worldwide|anywhere|global)\b",
    re.IGNORECASE,
)

REMOTE_INDIA_HINT_RE = re.compile(
    r"\b(remote[\s,-]*india|work from home|wfh|anywhere in india|pan[\s-]*india|india\s*\(remote\))\b",
    re.IGNORECASE,
)

WORLDWIDE_REMOTE_RE = re.compile(
    r"\b(worldwide|anywhere(?:\s+in\s+the\s+world)?|global(?:ly)?\s+remote|remote\s*[-–—:,/\(]*\s*(?:worldwide|global|anywhere|international)|"
    r"hire(?:s|ing)?\s+(?:globally|worldwide|internationally|anywhere)|work\s+from\s+anywhere|"
    r"100%\s+remote\s*[-–]\s*global|fully\s+distributed|async[\s-]*first\s+global)\b",
    re.IGNORECASE,
)

INDIA_ELIGIBLE_RE = re.compile(
    r"\b(india|ist|utc\s*\+?\s*5:?30|apac|south\s+asia|global|worldwide|anywhere|eor|deel|remote\.com|contractor|b2b)\b",
    re.IGNORECASE,
)

GEO_HARD_BLOCK_RE = re.compile(
    r"\b(must\s+(?:be\s+)?(?:located|reside|based|authorized|legally\s+authorized)\s+in\s+(?:the\s+)?(?:us|usa|u\.s\.|united states|uk|united kingdom|canada|eu|europe|germany|australia|singapore)|"
    r"us\s+citizens?\s+only|u\.s\.\s+citizens?\s+only|us\s+persons?\s+only|security\s+clearance|ts/sci|secret\s+clearance|"
    r"no\s+(?:visa\s+)?sponsorship|unable\s+to\s+sponsor|cannot\s+sponsor|will\s+not\s+sponsor|"
    r"not\s+eligible\s+for\s+(?:visa\s+)?sponsorship|us\s+only|usa\s+only|uk\s+only|eu\s+only|canada\s+only|only\s+(?:us|uk|eu|canada|australia)[- ]based|"
    r"must\s+live\s+in\s+(?:the\s+)?(?:us|usa|uk|canada|eu|europe|australia))\b",
    re.IGNORECASE,
)

VISA_SPONSOR_RE = re.compile(
    r"\b(visa\s+sponsor(?:ship|ed|ing)?|relocation\s+(?:assistance|package|support|provided|available)|"
    r"sponsor(?:s|ing)?\s+(?:work\s+)?(?:visa|permit)|skilled\s+worker\s+visa|blue\s+card|h-?1b|ep\s+sponsorship)\b",
    re.IGNORECASE,
)

EOR_CONTRACT_RE = re.compile(
    r"\b(eor|employer\s+of\s+record|deel|remote\.com|oyster|contractor|b2b\s+contract|independent\s+contractor|1099|c2c)\b",
    re.IGNORECASE,
)

TZ_REQ_RE = re.compile(
    r"\b((?:overlap|hours|time\s*zone|tz)\s*(?:with|in|:)?\s*(?:us|est|edt|pst|pdt|cst|uk|gmt|bst|cet|cest|emea|eu|ist|apac|aest|sgt|gst)|"
    r"utc\s*[+-]\s*\d{1,2}(?::\d{2})?(?:\s*(?:to|-|–)\s*utc\s*[+-]\s*\d{1,2}(?::\d{2})?)?|"
    r"async[\s-]*first)\b",
    re.IGNORECASE,
)

# Agency / product studio detection cues
AGENCY_NAME_RE = re.compile(
    r"\b(agency|studio|studios|labs|consultancy|consulting|digital|software\s+house|"
    r"dev\s*shop|interactive|collective|partners|ventures|forge|foundry|works|craft)\b",
    re.IGNORECASE,
)
AGENCY_JD_RE = re.compile(
    r"\b(client\s+(?:projects?|work|engagements?|delivery|facing)|our\s+clients|digital\s+product\s+studio|"
    r"software\s+(?:development\s+)?agency|bespoke\s+software|build\s+products?\s+for\s+startups|"
    r"staff\s+augmentation|dedicated\s+engineering\s+team|agency\s+environment)\b",
    re.IGNORECASE,
)

EXP_RANGE_RE = re.compile(
    r"(?<![0-9.])(\d{1,2}(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d{1,2}(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?|yoe)\b",
    re.IGNORECASE,
)
URL_EXP_RANGE_RE = re.compile(r"-(\d{1,2})-to-(\d{1,2})-years?-", re.IGNORECASE)
EXP_PLUS_RE = re.compile(
    r"(?:minimum|min\.?|at\s*least|requires?|experience\s*(?:of|:)?)\s*(\d{1,2}(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?|yoe)\b|"
    r"(?<![0-9.])(\d{1,2}(?:\.\d+)?)\s*\+\s*(?:years?|yrs?|yoe)\b",
    re.IGNORECASE,
)

CORE_WEB_KEYWORDS: tuple[tuple[str, int], ...] = (
    ("typescript", 14),
    ("react", 14),
    ("react.js", 14),
    ("next.js", 14),
    ("nextjs", 14),
    ("node.js", 14),
    ("nodejs", 14),
    ("nestjs", 14),
    ("express", 10),
    ("express.js", 10),
    ("javascript", 8),
    ("postgresql", 9),
    ("postgres", 9),
    ("prisma", 7),
    ("redis", 7),
    ("mongodb", 7),
    ("redux", 6),
    ("zustand", 6),
    ("tailwind", 6),
    ("rest api", 6),
    ("multi-tenant", 8),
    ("rbac", 6),
    ("playwright", 5),
    ("docker", 5),
    ("convex", 8),
    ("clerk", 6),
)

AI_BONUS_KEYWORDS: tuple[tuple[str, int], ...] = (
    ("rag", 10),
    ("llm", 9),
    ("openai", 7),
    ("genai", 7),
    ("generative ai", 7),
    ("agentic", 7),
    ("applied ai", 9),
    ("vercel ai", 9),
    ("cohere", 8),
    ("streaming", 5),
    ("sse", 5),
    ("vapi", 6),
)

MATCH_KEYWORDS: tuple[tuple[str, int], ...] = CORE_WEB_KEYWORDS + AI_BONUS_KEYWORDS

WEB_FRAMEWORK_KEYS = {
    "typescript", "react", "react.js", "next.js", "nextjs", "node.js", "nodejs", "nestjs", "express", "express.js",
}

PURE_ML_RESEARCH_RE = re.compile(
    r"\b(pytorch|tensorflow|cuda|pre[\s-]*train(?:ing)?|post[\s-]*training|rlhf|sft\b|distillation|"
    r"kernel\s+optimization|computer\s+vision|research\s+scientist|mlops|fine[\s-]*tuning\s+foundation|"
    r"silicon|benchmark(?:ing)?\s+gpus?|keras|jax\b)\b",
    re.IGNORECASE,
)
PURE_PYTHON_AI_RE = re.compile(
    r"\b(langchain|langgraph|llamaindex|vertex\s*ai|bedrock)\b",
    re.IGNORECASE,
)

JD_WRONG_STACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("REJECT_JD_JAVA_PRIMARY", re.compile(r"\b(?:must\s+have\s+skills\s*:?\s*java|java\s+full\s*stack|experience\s+with\s+java\s+full\s*stack)\b", re.IGNORECASE)),
    ("REJECT_JD_DOTNET_PRIMARY", re.compile(r"\b(?:seeking\s+a\s+talented\s+\.net\s+developer|asp\s*\.net(?:\s+mvc|\s+core)?|\.net\s+core)\b", re.IGNORECASE)),
    ("REJECT_JD_ANGULARJS_MEAN", re.compile(r"\b(?:angularjs|mean\s+stack\s*\(mongodb,\s*express\.js,\s*angularjs\))\b", re.IGNORECASE)),
)

JD_SENIOR_5PLUS_RE = re.compile(
    r"\b(?:seeking\s+(?:an?\s+)?experienced\s+[\w\s/-]{2,35}\s+with\s+(?:[5-9]|1\d)\+\s*years|"
    r"(?:this\s+is\s+a\s+)?(?:mid-)?senior\s+level\s+role\s+for\s+someone\s+with\s+(?:[5-9]|1\d)\+\s*years)\b",
    re.IGNORECASE,
)

JD_NEGATIVE_PATTERNS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("java/spring-in-jd", re.compile(r"\b(java\s*(?:and|&|,|/)\s*spring\s*boot|spring\s*boot)\b", re.IGNORECASE), -15),
    ("dotnet/csharp-in-jd", re.compile(r"\b(asp\.net|\.net\s*core|c#)\b", re.IGNORECASE), -15),
    ("senior-in-jd-intro", re.compile(r"\bseeking\s+(?:a|an)\s+(?:highly\s+skilled\s+)?senior\b", re.IGNORECASE), -10),
)

_COUNTRY_CURRENCY_MAP: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\b(united kingdom|uk|england|scotland|london|manchester|bristol|edinburgh|cambridge)\b", re.I), "UK", "GBP"),
    (re.compile(r"\b(united states|usa|u\.s\.|new york|san francisco|austin|seattle|boston|los angeles|chicago|delaware)\b", re.I), "US", "USD"),
    (re.compile(r"\b(canada|toronto|vancouver|montreal|ottawa|waterloo)\b", re.I), "CA", "CAD"),
    (re.compile(r"\b(australia|sydney|melbourne|brisbane|perth|adelaide)\b", re.I), "AU", "AUD"),
    (re.compile(r"\b(singapore)\b", re.I), "SG", "SGD"),
    (re.compile(r"\b(dubai|uae|united arab emirates|abu dhabi|sharjah)\b", re.I), "AE", "AED"),
    (re.compile(r"\b(switzerland|zurich|geneva|basel)\b", re.I), "CH", "CHF"),
    (re.compile(r"\b(germany|berlin|munich|hamburg|frankfurt|cologne|stuttgart)\b", re.I), "DE", "EUR"),
    (re.compile(r"\b(netherlands|amsterdam|rotterdam|utrecht|eindhoven|hague)\b", re.I), "NL", "EUR"),
    (re.compile(r"\b(ireland|dublin|cork)\b", re.I), "IE", "EUR"),
    (re.compile(r"\b(sweden|stockholm|gothenburg)\b", re.I), "SE", "SEK"),
    (re.compile(r"\b(norway|oslo)\b", re.I), "NO", "NOK"),
    (re.compile(r"\b(denmark|copenhagen)\b", re.I), "DK", "DKK"),
    (re.compile(r"\b(poland|warsaw|krakow|wroclaw)\b", re.I), "PL", "PLN"),
    (re.compile(r"\b(france|paris|lyon|spain|madrid|barcelona|portugal|lisbon|estonia|tallinn|finland|helsinki|austria|vienna|belgium|europe|eu\b|emea)\b", re.I), "EU", "EUR"),
    (re.compile(r"\b(new zealand|auckland|wellington)\b", re.I), "NZ", "NZD"),
    (re.compile(r"\b(saudi|riyadh)\b", re.I), "SA", "SAR"),
    (re.compile(r"\b(qatar|doha)\b", re.I), "QA", "QAR"),
    (re.compile(r"\b(japan|tokyo)\b", re.I), "JP", "JPY"),
    (re.compile(r"\b(india|bengaluru|bangalore|hyderabad|gurugram|gurgaon|noida|delhi|pune|chennai|faridabad|mumbai)\b", re.I), "IN", "INR"),
)

_CURRENCY_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("₹", "INR"), ("rs.", "INR"), ("inr", "INR"),
    ("a$", "AUD"), ("aud", "AUD"),
    ("c$", "CAD"), ("cad", "CAD"),
    ("s$", "SGD"), ("sgd", "SGD"),
    ("nz$", "NZD"), ("nzd", "NZD"),
    ("chf", "CHF"),
    ("aed", "AED"),
    ("£", "GBP"), ("gbp", "GBP"),
    ("€", "EUR"), ("eur", "EUR"),
    ("pln", "PLN"), ("sek", "SEK"), ("nok", "NOK"), ("dkk", "DKK"),
    ("$", "USD"), ("usd", "USD"),
)


def classify_company_type(company: str, desc: str = "", site: str = "", hint: str = "") -> str:
    """Classify employer as startup, agency, mnc, or unknown (deterministic)."""
    if hint in ("startup", "agency", "mnc"):
        return hint
    comp_low = f" {(company or '').lower()} "
    for mnc in MNC_BLOCKLIST_NAMES:
        if mnc in comp_low:
            return "mnc"
    if AGENCY_NAME_RE.search(company or "") or AGENCY_JD_RE.search((desc or "")[:2500]):
        return "agency"
    if site in ("wellfound", "wellfound_global", "hn", "himalayas", "ats", "yc"):
        return "startup"
    if re.search(r"\b(seed|series\s+[abc]|yc\s+[ws]\d{2}|backed\s+by|early[\s-]*stage|founding\s+engineer)\b", (desc or "")[:2000], re.I):
        return "startup"
    return "unknown"


def is_repost_or_spam(company: str) -> bool:
    low = (company or "").lower().strip()
    return any(spam in low for spam in REPOST_SPAM_COMPANIES)


def detect_country_and_currency(location: str, default_country: str = "", default_currency: str = "") -> tuple[str, str]:
    loc = location or ""
    for pat, c_code, curr in _COUNTRY_CURRENCY_MAP:
        if pat.search(loc):
            return c_code, curr
    return default_country, default_currency


def extract_experience_bounds(text: str) -> tuple[float | None, float | None, str]:
    """Extract conservative min/max years of experience (fixes reversed ranges & bare N+ year)."""
    mins: list[tuple[float, float | None, str]] = []
    for m in EXP_RANGE_RE.finditer(text):
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo > hi and 0 <= hi <= 20 and lo <= 20:
            # Handle reversed typos like "5 to 4 years" conservatively
            lo, hi = hi, lo
        if 0 <= lo <= hi <= 20:
            mins.append((lo, hi, m.group(0)))
    for m in EXP_PLUS_RE.finditer(text):
        raw_val = next((g for g in m.groups() if g), None)
        if raw_val:
            val = float(raw_val)
            if 0 <= val <= 20:
                mins.append((val, None, m.group(0)))
    if not mins:
        return None, None, ""
    lo, hi, snippet = max(mins, key=lambda x: (x[0], x[1] or 0.0))
    return lo, hi, snippet


def _parse_posted_date(raw: str) -> date | None:
    s = (raw or "").strip()[:10]
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_salary_to_annual_usd(
    salary_text: str,
    *,
    default_currency: str = "",
) -> tuple[str, float | None, float | None]:
    """Parse multi-currency salary strings into (currency, annual_min_usd, annual_max_usd).

    Handles `INR 800,000-1,500,000 yearly`, `₹8-15 LPA`, `$120k-$160k`, `£55,000 - £70,000`,
    `€50k - €75k`, `SGD 5,000-8,000 monthly`, `AED 12,000-18,000/month`, `$40-$60/hr`.
    """
    raw = (salary_text or "").strip()
    if not raw:
        return default_currency, None, None
    low = raw.lower()

    currency = default_currency.upper()
    for sym, code in _CURRENCY_SYMBOLS:
        if sym in low:
            currency = code
            break
    if not currency:
        currency = "INR" if "lpa" in low or "lakhs" in low or "lakh" in low else "USD"

    # Special INR LPA handling (e.g. "8 - 14 LPA", "₹7.5L", "10 LPA")
    if currency == "INR" and re.search(r"\b(lpa|lakh|lakhs|lac|lacs)\b|\d(?:\.\d+)?\s*l\b", low):
        nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", low)]
        if nums:
            lo_inr = nums[0] * 100_000.0
            hi_inr = (nums[1] if len(nums) > 1 else nums[0]) * 100_000.0
            fx = FX_TO_USD["INR"]
            return "INR", round(lo_inr * fx, 0), round(hi_inr * fx, 0)

    # Extract numeric tokens with optional k suffix
    toks = re.findall(r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k)?", low)
    vals: list[float] = []
    for num_str, k_flag in toks:
        v = float(num_str.replace(",", ""))
        if k_flag:
            v *= 1000.0
        if v > 0:
            vals.append(v)
    if not vals:
        return currency, None, None
    if len(vals) == 1:
        lo_v = hi_v = vals[0]
    else:
        lo_v, hi_v = min(vals[0], vals[1]), max(vals[0], vals[1])

    # Determine interval multiplier -> annualized native currency
    if re.search(r"\b(hr|hour|hourly|/h)\b", low):
        lo_v *= 2000.0
        hi_v *= 2000.0
    elif re.search(r"\b(mo|month|monthly|/m|per month)\b", low):
        lo_v *= 12.0
        hi_v *= 12.0
    elif re.search(r"\b(day|daily|/d)\b", low):
        lo_v *= 240.0
        hi_v *= 240.0
    else:
        # Infer shorthand like "$80 - 120" -> thousands if small for annual USD/GBP/EUR/CAD/AUD
        if currency in ("USD", "GBP", "EUR", "CAD", "AUD", "CHF", "NZD") and hi_v < 500:
            lo_v *= 1000.0
            hi_v *= 1000.0

    fx = FX_TO_USD.get(currency, 1.0)
    return currency, round(lo_v * fx, 0), round(hi_v * fx, 0)


def _annual_inr_max(salary_text: str) -> float | None:
    """Backward-compatible helper returning annualized INR max when explicitly stated in INR."""
    currency, _, hi_usd = parse_salary_to_annual_usd(salary_text)
    if currency != "INR" or hi_usd is None:
        return None
    return hi_usd / FX_TO_USD["INR"]


def clean_description(description: str, max_chars: int = 3500) -> str:
    """Compact whitespace and cap JD length for cheap batched LLM scoring."""
    text = re.sub(r"[ \t]+", " ", (description or "").strip())
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n...[truncated]"


def evaluate_job(
    job: RawJob,
    max_desc_chars: int = 3500,
    max_age_days: int | None = None,
    reference_date: date | None = None,
) -> FilterResult:
    """Apply market-aware deterministic gates (0 LLM tokens).

    v2 rules (user-confirmed 2026-12-20):
    - Priority: international remote (worldwide / India-eligible) & boutique agencies;
      keep foreign relocation (even visa-unspecified) as a secondary filterable tier;
      keep India backup (Mumbai onsite excluded, ₹8 LPA floor).
    - Seniority: allow 3–5 YOE stretch for startups/agencies (hard-reject >=5 essential & Senior+ titles).
    - Applied AI / RAG / LLM roles INCLUDED when paired with TS/React/Next/Node core.
    - Pure ML research & AI-trainer/repost spam farms hard-rejected.
    """
    title = job.title or ""
    desc = job.description or ""
    loc = job.location or ""
    company = job.company or ""
    skills_str = " ".join(job.skills)
    market = (job.market or "india_backup").strip()

    if not title or not job.job_url:
        return FilterResult(passed=False, reject_reason="MISSING_TITLE_OR_URL", market=market)

    if is_repost_or_spam(company):
        return FilterResult(passed=False, reject_reason="REJECT_SPAM_REPOST_FARM", market=market)

    if re.search(r"\b(micro1|sovrano|outlier\.ai|mercor|dataannotation|remotasks|alignerr|ai\s+trainer|part[- ]time\s+work\s+from\s+home)\b", desc[:900], re.IGNORECASE):
        return FilterResult(passed=False, reject_reason="REJECT_SPAM_REPOST_FARM", market=market)

    effective_max_age = job.max_age_override_days if job.max_age_override_days is not None else max_age_days
    if effective_max_age is not None and job.date_posted:
        posted = _parse_posted_date(job.date_posted)
        ref = reference_date or datetime.now(timezone.utc).date()
        if posted is not None and (ref - posted).days > effective_max_age:
            return FilterResult(passed=False, reject_reason="REJECT_STALE_POSTING", market=market)

    if ENTRY_EXCLUDE_RE.search(title):
        return FilterResult(passed=False, reject_reason="REJECT_INTERN_FRESHER_PARTTIME", market=market)

    if NON_ENG_TITLE_RE.search(title):
        return FilterResult(passed=False, reject_reason="REJECT_NON_ENGINEERING_TITLE", market=market)

    if SENIOR_HARD_TITLE_RE.search(title):
        return FilterResult(passed=False, reject_reason="REJECT_SENIOR_TITLE", market=market)

    if WRONG_STACK_TITLE_RE.search(title):
        return FilterResult(passed=False, reject_reason="REJECT_WRONG_PRIMARY_STACK_TITLE", market=market)

    # Detect country/currency & company type
    country, currency = detect_country_and_currency(loc, job.country, job.currency)
    company_type = classify_company_type(company, desc, job.site)

    # Location & work_eligibility gate split by market
    work_eligibility = ""
    visa_contract_type = "unknown"
    tz_m = TZ_REQ_RE.search(desc[:3000])
    timezone_req = tz_m.group(0).strip()[:60] if tz_m else ""

    if EOR_CONTRACT_RE.search(f"{title} {desc[:3000]}"):
        visa_contract_type = "contractor" if re.search(r"\b(contractor|b2b|1099|c2c)\b", f"{title} {desc[:3000]}", re.I) else "eor"
    elif VISA_SPONSOR_RE.search(desc[:3000]):
        visa_contract_type = "sponsorship"
    else:
        visa_contract_type = "fulltime"

    has_target_india_city = bool(TARGET_INDIA_CITIES_RE.search(loc))
    remote_india = job.is_remote or bool(REMOTE_INDIA_HINT_RE.search(f"{title} {loc} {desc[:600]}"))

    if market in ("intl_remote", "agency"):
        # Hard-block explicit citizenship / no-sponsorship / strict local-residence restrictions
        if GEO_HARD_BLOCK_RE.search(f"{title} {loc} {desc[:3000]}"):
            return FilterResult(passed=False, reject_reason="REJECT_GEO_RESTRICTED", market=market, company_type=company_type, country=country, currency=currency)

        is_ww = bool(WORLDWIDE_REMOTE_RE.search(f"{loc} {desc[:1800]}"))
        has_india_elig = bool(INDIA_ELIGIBLE_RE.search(f"{loc} {desc[:2500]}"))
        has_visa = bool(VISA_SPONSOR_RE.search(desc[:3000]))

        if job.is_remote or "remote" in loc.lower():
            if is_ww:
                work_eligibility = "worldwide_remote"
            elif has_india_elig or has_target_india_city:
                work_eligibility = "india_eligible_remote"
            else:
                work_eligibility = "geo_restricted_remote"
        elif has_visa:
            work_eligibility = "relocation_sponsored"
        else:
            work_eligibility = "relocation_visa_unspecified"
    else:
        # India backup gate (fixes bug where "Dubai, Bengaluru (Remote)" was dropped for missing "india")
        if EXCLUDED_INDIA_CITIES_RE.search(loc) and not has_target_india_city and not remote_india:
            reason = "REJECT_EXCLUDED_CITY_MUMBAI" if "mumbai" in loc.lower() or "thane" in loc.lower() else "REJECT_EXCLUDED_CITY"
            return FilterResult(passed=False, reject_reason=reason, market=market, company_type=company_type)

        loc_head = loc.split(",")[0].split("(")[0].strip().lower()
        allowed_generic_heads = {
            "", "india", "remote", "delhi / ncr", "delhi ncr", "ncr",
            "ka", "ts", "tn", "hr", "up", "dl", "mh", "gj", "kl",
        }
        if loc_head and not has_target_india_city and not remote_india and loc_head not in allowed_generic_heads:
            if FOREIGN_COUNTRY_RE.search(loc):
                # Reclassify cleanly instead of discarding strong-currency roles that landed in India search!
                if currency in STRONG_CURRENCIES:
                    market = "intl_remote"
                    work_eligibility = "relocation_sponsored" if VISA_SPONSOR_RE.search(desc[:2500]) else "relocation_visa_unspecified"
                else:
                    return FilterResult(passed=False, reject_reason="REJECT_NON_INDIA_LOCATION", market=market, company_type=company_type)
            else:
                return FilterResult(passed=False, reject_reason="REJECT_EXCLUDED_CITY", market=market, company_type=company_type)
        elif FOREIGN_COUNTRY_RE.search(loc) and not has_target_india_city and "india" not in loc.lower():
            if currency in STRONG_CURRENCIES:
                market = "intl_remote"
                work_eligibility = "relocation_sponsored" if VISA_SPONSOR_RE.search(desc[:2500]) else "relocation_visa_unspecified"
            else:
                return FilterResult(passed=False, reject_reason="REJECT_NON_INDIA_LOCATION", market=market, company_type=company_type)
        else:
            work_eligibility = "india_remote" if remote_india else "india_hub"

    for jd_reason, jd_pat in JD_WRONG_STACK_PATTERNS:
        if jd_pat.search(desc[:2500]):
            return FilterResult(passed=False, reject_reason=jd_reason, market=market, company_type=company_type)

    if JD_SENIOR_5PLUS_RE.search(desc[:1500]):
        return FilterResult(passed=False, reject_reason="REJECT_EXP_MIN_5_PLUS", market=market, company_type=company_type)

    # Multi-currency salary parsing & floor gate
    parsed_curr, sal_min_usd, sal_max_usd = parse_salary_to_annual_usd(job.salary_text, default_currency=currency)
    if parsed_curr:
        currency = parsed_curr
    if job.salary_source != "estimated" and sal_max_usd is not None:
        if currency == "INR":
            annual_inr_hi = sal_max_usd / FX_TO_USD["INR"]
            if 150_000 <= annual_inr_hi < INDIA_SALARY_FLOOR_INR:
                return FilterResult(
                    passed=False, reject_reason="REJECT_BELOW_SALARY_FLOOR",
                    market=market, company_type=company_type, country=country, currency=currency,
                    salary_min_usd=sal_min_usd, salary_max_usd=sal_max_usd,
                )
        elif currency in STRONG_CURRENCIES and sal_max_usd < INTL_SANITY_FLOOR_USD:
            pass  # Ignore malformed/partial numbers (e.g. equity-only placeholder or monthly typo)

    # Experience extraction & v2 stretch gate:
    # Allow 3-5 YOE stretch for non-Senior+ titles; hard-reject >=5 min essential.
    exp_min, exp_max, exp_snippet = extract_experience_bounds(f"{job.experience_range}\n{title}\n{desc[:4500]}")
    if exp_min is None and job.job_url:
        m_url = URL_EXP_RANGE_RE.search(job.job_url)
        if m_url:
            exp_min, exp_max = float(m_url.group(1)), float(m_url.group(2))
            exp_snippet = f"{int(exp_min)}-{int(exp_max)} years (URL)"

    if SENIOR_FLEX_TITLE_RE.search(title):
        # Allow Senior/Sr./Lead roles whose JD omits explicit YOE (common at startups & product companies)
        # so the LLM curation pass evaluates them instead of hard-dropping potential fits like MTS / Founding / Mid-Senior.
        # Hard-reject only when explicit min YOE > 4 (e.g. 5+ yrs required).
        if exp_min is not None and exp_min > 4.0:
            return FilterResult(
                passed=False, reject_reason="REJECT_SENIOR_TITLE",
                exp_years_min=exp_min, exp_years_max=exp_max, exp_snippet=exp_snippet,
                market=market, company_type=company_type, country=country, currency=currency,
            )

    if exp_min is not None and exp_min >= 5.0:
        return FilterResult(
            passed=False, reject_reason="REJECT_EXP_MIN_5_PLUS",
            exp_years_min=exp_min, exp_years_max=exp_max, exp_snippet=exp_snippet,
            market=market, company_type=company_type, country=country, currency=currency,
        )

    haystack = f"{title}\n{skills_str}\n{desc}".lower()
    core_matched: list[str] = []
    ai_matched: list[str] = []
    score = 35
    if CORE_STACK_TITLE_RE.search(title):
        score += 12
    for kw, weight in CORE_WEB_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", haystack):
            core_matched.append(kw)
            score += weight
    has_web_fw = any(k in WEB_FRAMEWORK_KEYS for k in core_matched)

    for kw, weight in AI_BONUS_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", haystack):
            ai_matched.append(kw)
            if has_web_fw:
                score += weight

    matched = core_matched + ai_matched

    # v2 AI gate: allow Applied AI / RAG / LLM roles with TS/React/Next/Node core;
    # still reject pure ML research / CUDA / PyTorch / SFT roles without web core.
    has_web_title = bool(re.search(
        r"\b(react(?!\s+native)|next\.?js|typescript|node\.?js|nestjs|full[\s-]*stack|frontend|front[\s-]*end|backend|back[\s-]*end|product\s+engineer|founding\s+engineer)\b",
        title, re.IGNORECASE,
    ))
    if len(desc) >= 60 or PURE_ML_RESEARCH_RE.search(desc[:2500]):
        if PURE_ML_RESEARCH_RE.search(desc[:2500]) and not has_web_fw and not has_web_title:
            return FilterResult(passed=False, reject_reason="REJECT_PURE_ML_RESEARCH", market=market, company_type=company_type)
        if AI_TITLE_RE.search(title) and not has_web_fw and not has_web_title:
            if PURE_PYTHON_AI_RE.search(desc[:2500]) or re.search(r"\bpython\b", desc[:1000], re.I) or len(desc) >= 400:
                return FilterResult(passed=False, reject_reason="REJECT_AI_NO_WEB_CORE", market=market, company_type=company_type)

    if len(desc) >= 400 and not core_matched and not CORE_STACK_TITLE_RE.search(title):
        return FilterResult(passed=False, reject_reason="REJECT_NO_STACK_OVERLAP", market=market, company_type=company_type)

    negative_signals: list[str] = []
    if exp_min is not None:
        if exp_min <= 3.0 and (exp_max is None or exp_max <= 5.0):
            score += 15
        elif 3.0 < exp_min < 5.0:
            score += 4
            negative_signals.append(f"stretch-{int(exp_min)}+-yoe")
            score -= 6
    if exp_max is not None and exp_max >= 7.0:
        negative_signals.append(f"wide-range-{int(exp_max)}y")
        score -= 5

    # v2 priority boosts for international remote, strong currency, boutique agency/startup
    if market in ("intl_remote", "agency"):
        if work_eligibility == "worldwide_remote":
            score += 12
        elif work_eligibility == "india_eligible_remote":
            score += 10
        elif work_eligibility == "relocation_sponsored":
            score += 6
        elif work_eligibility == "geo_restricted_remote":
            negative_signals.append("geo-remote-check")
            score -= 6
    if company_type == "agency":
        score += 6
    elif company_type == "startup":
        score += 5
    elif company_type == "mnc":
        negative_signals.append("mnc-hidden-default")
        score -= 10
    if visa_contract_type in ("eor", "contractor"):
        score += 5

    for label, pattern, penalty in JD_NEGATIVE_PATTERNS:
        if pattern.search(desc[:1500]):
            negative_signals.append(label)
            score += penalty

    if job.emails_from_board:
        score += 5

    return FilterResult(
        passed=True,
        matched_keywords=matched,
        exp_years_min=exp_min,
        exp_years_max=exp_max,
        exp_snippet=exp_snippet,
        negative_signals=negative_signals,
        heuristic_score=max(0, min(score, 100)),
        clean_description=clean_description(desc, max_desc_chars),
        market=market,
        company_type=company_type,
        country=country,
        currency=currency,
        salary_min_usd=sal_min_usd,
        salary_max_usd=sal_max_usd,
        work_eligibility=work_eligibility,
        visa_contract_type=visa_contract_type,
        timezone_req=timezone_req,
    )
