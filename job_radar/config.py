"""Configuration and market-aware query matrix for Job Radar v2."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
RUNS_DIR = BASE_DIR / "runs"
OUTPUT_DIR = BASE_DIR / "output"
DB_PATH = DATA_DIR / "jobs.db"

# ---------------------------------------------------------------------------
# Site groups (Fast default skips Playwright LinkedIn guest; opt in with --with-linkedin)
# ---------------------------------------------------------------------------

INTL_API_SITES: tuple[str, ...] = (
    "himalayas",
    "jobicy",
    "remotive",
    "arbeitnow",
    "wwr",
    "hn",
    "remoteok",
    "ats",
    "wellfound_global",
)
INTL_INDEED_SITE: str = "indeed_intl"
INDIA_BOARD_SITES: tuple[str, ...] = (
    "indeed",
    "glassdoor",
    "naukri",
    "hirist",
    "instahyre",
    "wellfound",
)
CONNECTOR_SITES: tuple[str, ...] = ("hirist", "instahyre", "wellfound", "linkedin")
LINKEDIN_SITE: str = "linkedin"
LINKEDIN_POSTS_SITE: str = "linkedin_posts"

# Daily default (~2-10 min intl-only / ~30 min full sweep, zero Playwright account-risk).
DEFAULT_SITES: tuple[str, ...] = (
    *INTL_API_SITES,
    INTL_INDEED_SITE,
    *INDIA_BOARD_SITES,
)
ALL_KNOWN_SITES: tuple[str, ...] = (*DEFAULT_SITES, LINKEDIN_SITE, LINKEDIN_POSTS_SITE)

# ---------------------------------------------------------------------------
# Currency & Compensation Normalization (approximate FX bands for filtering/sorting ONLY)
# Never quote FX-converted USD numbers to employers as their stated offer.
# ---------------------------------------------------------------------------

STRONG_CURRENCIES: tuple[str, ...] = (
    "USD", "GBP", "EUR", "CHF", "CAD", "AUD", "SGD", "NZD",
    "AED", "SAR", "QAR", "SEK", "NOK", "DKK", "PLN", "HKD", "JPY",
)

FX_TO_USD: dict[str, float] = {
    "USD": 1.0,
    "GBP": 1.27,
    "EUR": 1.08,
    "CHF": 1.14,
    "CAD": 0.72,
    "AUD": 0.64,
    "NZD": 0.59,
    "SGD": 0.75,
    "AED": 0.272,
    "SAR": 0.267,
    "QAR": 0.275,
    "SEK": 0.095,
    "NOK": 0.092,
    "DKK": 0.145,
    "PLN": 0.25,
    "HKD": 0.128,
    "JPY": 0.0066,
    "INR": 0.0118,  # ~84.7 INR/USD
}

INDIA_SALARY_FLOOR_INR: float = 800_000.0  # ₹8 LPA hard floor (expected ₹9+ LPA)
INTL_SANITY_FLOOR_USD: float = 12_000.0  # Ignore obvious stipend/glitch numbers below $12k/yr

# ---------------------------------------------------------------------------
# Company-type classification (hidden MNCs remain queryable via dashboard toggle)
# ---------------------------------------------------------------------------

REPOST_SPAM_COMPANIES: tuple[str, ...] = (
    "mercor", "outlier", "crossing hurdles", "jobgether", "joblet", "crewlia",
    "dataannotation", "data annotation", "remotasks", "alignerr", "micro1",
    "invisible technologies", "oneforma", "appen", "mindrift", "stellar ai",
    "telus digital ai", "rws trainai", "scale ai", "snorkel ai",
)

MNC_BLOCKLIST_NAMES: tuple[str, ...] = (
    "tcs", "tata consultancy", "infosys", "wipro", "hcltech", "hcl technologies",
    "tech mahindra", "cognizant", "capgemini", "accenture", "genpact", "ntt data",
    "dxc technology", "ltimindtree", "mphasis", "persistent systems", "birlasoft",
    "virtusa", "hexaware", "ust global", "coforge", "zensar",
    "deloitte", "ey ", "ernst & young", "pwc", "pricewaterhouse", "kpmg",
    "mckinsey", "bcg", "bain & company", "epam", "thoughtworks", "globant",
    "publicis sapient", "slalom", "nagarro",
    "amazon", "aws", "google", "alphabet", "microsoft", "meta", "facebook",
    "apple", "netflix", "nvidia", "intel", "amd", "qualcomm", "samsung",
    "adobe", "oracle", "sap", "ibm", "cisco", "vmware", "broadcom", "salesforce",
    "servicenow", "workday", "intuit", "paypal", "visa", "mastercard",
    "ebay", "uber", "lyft", "airbnb", "booking.com", "expedia", "walmart",
    "target", "tesco", "ikea", "siemens", "bosch", "philips", "honeywell",
    "ge ", "general electric", "schneider electric", "abb", "ericsson", "nokia",
    "hsbc", "barclays", "jpmorgan", "jp morgan", "goldman sachs", "morgan stanley",
    "citibank", "citi", "wells fargo", "bank of america", "deutsche bank",
    "bnp paribas", "societe generale", "ubs", "credit suisse", "american express",
    "capital one", "fidelity", "blackrock", "thomson reuters", "metlife",
    "unitedhealth", "optum", "cigna", "humana", "pfizer", "roche", "novartis",
    "sanofi", "astrazeneca", "iqvia", "broadridge", "factset", "gartner",
    "trinet", "s&p global", "moody's", "bloomberg", "nielseniq", "wex",
    "stryker", "medtronic", "evalueserve", "conduent", "verizon", "at&t",
    "comcast", "vodafone", "t-mobile", "deutsche telekom", "airtel", "jio",
    "flipkart", "zomato", "swiggy", "meesho", "phonepe", "paytm", "razorpay",
    "byju", "ola ", "make my trip", "makemytrip", "indegene", "exl", "wns",
    "fractal analytics", "mu sigma", "zs associates",
    "canonical", "gitlab", "automattic", "redhat", "red hat", "suse",
)

# ---------------------------------------------------------------------------
# India Backup Hubs (Mumbai onsite/hybrid excluded per candidate profile)
# ---------------------------------------------------------------------------

DEFAULT_LOCATIONS: tuple[dict[str, str | bool], ...] = (
    {
        "code": "REM",
        "label": "Remote India",
        "tier": "CORE",
        "indeed_location": "India",
        "glassdoor_location": "India",
        "naukri_location": "India",
        "linkedin_location": "India",
        "is_remote": True,
    },
    {
        "code": "BLR",
        "label": "Bengaluru",
        "tier": "A",
        "indeed_location": "Bengaluru, Karnataka, India",
        "glassdoor_location": "Bengaluru, India",
        "naukri_location": "Bengaluru",
        "linkedin_location": "Bengaluru, Karnataka, India",
        "is_remote": False,
    },
    {
        "code": "HYD",
        "label": "Hyderabad",
        "tier": "A",
        "indeed_location": "Hyderabad, Telangana, India",
        "glassdoor_location": "Hyderabad, India",
        "naukri_location": "Hyderabad",
        "linkedin_location": "Hyderabad, Telangana, India",
        "is_remote": False,
    },
    {
        "code": "GUR",
        "label": "Gurugram",
        "tier": "A",
        "indeed_location": "Gurugram, Haryana, India",
        "glassdoor_location": "Gurgaon, India",
        "naukri_location": "Gurugram",
        "linkedin_location": "Gurugram, Haryana, India",
        "is_remote": False,
    },
    {
        "code": "NOI",
        "label": "Noida",
        "tier": "A",
        "indeed_location": "Noida, Uttar Pradesh, India",
        "glassdoor_location": "Noida, India",
        "naukri_location": "Noida",
        "linkedin_location": "Noida, Uttar Pradesh, India",
        "is_remote": False,
    },
    {
        "code": "PUN",
        "label": "Pune",
        "tier": "B",
        "indeed_location": "Pune, Maharashtra, India",
        "glassdoor_location": "Pune, India",
        "naukri_location": "Pune",
        "linkedin_location": "Pune, Maharashtra, India",
        "is_remote": False,
    },
    {
        "code": "CHE",
        "label": "Chennai",
        "tier": "B",
        "indeed_location": "Chennai, Tamil Nadu, India",
        "glassdoor_location": "Chennai, India",
        "naukri_location": "Chennai",
        "linkedin_location": "Chennai, Tamil Nadu, India",
        "is_remote": False,
    },
    {
        "code": "DEL",
        "label": "Delhi",
        "tier": "B",
        "indeed_location": "New Delhi, Delhi, India",
        "glassdoor_location": "New Delhi, India",
        "naukri_location": "Delhi",
        "linkedin_location": "New Delhi, Delhi, India",
        "is_remote": False,
    },
)

# ---------------------------------------------------------------------------
# International Market Targets (Strong-currency remote + relocation)
# ---------------------------------------------------------------------------

INTL_INDEED_MARKETS: tuple[dict[str, str | int], ...] = (
    {"code": "US", "country_indeed": "USA", "location": "Remote", "currency": "USD", "results_wanted": 60},
    {"code": "UK", "country_indeed": "UK", "location": "Remote", "currency": "GBP", "results_wanted": 50},
    {"code": "CA", "country_indeed": "Canada", "location": "Remote", "currency": "CAD", "results_wanted": 35},
    {"code": "AU", "country_indeed": "Australia", "location": "Remote", "currency": "AUD", "results_wanted": 35},
    {"code": "DE", "country_indeed": "Germany", "location": "Remote", "currency": "EUR", "results_wanted": 35},
    {"code": "NL", "country_indeed": "Netherlands", "location": "Remote", "currency": "EUR", "results_wanted": 30},
    {"code": "SG", "country_indeed": "Singapore", "location": "Singapore", "currency": "SGD", "results_wanted": 30},
    {"code": "AE", "country_indeed": "United Arab Emirates", "location": "Dubai", "currency": "AED", "results_wanted": 30},
    {"code": "IE", "country_indeed": "Ireland", "location": "Remote", "currency": "EUR", "results_wanted": 30},
    {"code": "SE", "country_indeed": "Sweden", "location": "Remote", "currency": "SEK", "results_wanted": 30},
    {"code": "CH", "country_indeed": "Switzerland", "location": "Remote", "currency": "CHF", "results_wanted": 25},
    {"code": "PL", "country_indeed": "Poland", "location": "Remote", "currency": "PLN", "results_wanted": 30},
)

INTL_INDEED_QUERY = (
    '("Full Stack" OR "Frontend" OR "Backend" OR "Software Engineer" OR "AI Engineer") '
    '(React OR TypeScript OR "Node.js")'
)

# Public remote API query terms (Himalayas / WWR / Wellfound global)
HIMALAYAS_QUERIES: tuple[str, ...] = (
    "full stack",
    "software engineer",
    "typescript",
    "react",
    "next.js",
    "node.js",
    "nestjs",
    "frontend",
    "backend",
    "product engineer",
    "ai engineer",
    "founding engineer",
)

WWR_RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("FullStack", "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss"),
    ("Frontend", "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss"),
    ("Backend", "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss"),
    ("AllProg", "https://weworkremotely.com/categories/remote-programming-jobs.rss"),
)

WELLFOUND_GLOBAL_SLUGS: tuple[dict[str, str | int], ...] = (
    {"code": "FS", "role_track": "FullStack", "search_term": "full-stack-engineer", "results_wanted": 45},
    {"code": "FE", "role_track": "Frontend", "search_term": "frontend-engineer", "results_wanted": 35},
    {"code": "BE", "role_track": "Backend", "search_term": "backend-engineer", "results_wanted": 35},
    {"code": "AI", "role_track": "AI (FullStack)", "search_term": "ai-engineer", "results_wanted": 35},
    {"code": "SWE", "role_track": "FullStack", "search_term": "software-engineer", "results_wanted": 35},
)

# Startup / agency public ATS boards (unauthenticated JSON APIs — zero Playwright!).
# Users can add more slugs here or inside the `agencies` table (auto-polled too).
ATS_SEED_BOARDS: tuple[dict[str, str], ...] = (
    # Verified live remote-friendly startups & modern dev-tool/AI companies (audited 2026-12-27)
    {"company": "Linear", "ats": "ashby", "slug": "linear", "company_type": "startup"},
    {"company": "Supabase", "ats": "ashby", "slug": "supabase", "company_type": "startup"},
    {"company": "PostHog", "ats": "ashby", "slug": "posthog", "company_type": "startup"},
    {"company": "Resend", "ats": "ashby", "slug": "resend", "company_type": "startup"},
    {"company": "LangChain", "ats": "ashby", "slug": "langchain", "company_type": "startup"},
    {"company": "Railway", "ats": "ashby", "slug": "railway", "company_type": "startup"},
    {"company": "Vapi", "ats": "ashby", "slug": "vapi", "company_type": "startup"},
    {"company": "Clerk", "ats": "ashby", "slug": "clerk", "company_type": "startup"},
    {"company": "Mintlify", "ats": "ashby", "slug": "mintlify", "company_type": "startup"},
    {"company": "Inngest", "ats": "ashby", "slug": "inngest", "company_type": "startup"},
    {"company": "ElevenLabs", "ats": "ashby", "slug": "elevenlabs", "company_type": "startup"},
    {"company": "Vercel", "ats": "greenhouse", "slug": "vercel", "company_type": "startup"},
    {"company": "Grafana Labs", "ats": "greenhouse", "slug": "grafanalabs", "company_type": "startup"},
    {"company": "Intercom", "ats": "greenhouse", "slug": "intercom", "company_type": "startup"},
    {"company": "Algolia", "ats": "greenhouse", "slug": "algolia", "company_type": "startup"},
    {"company": "Knock", "ats": "ashby", "slug": "knock", "company_type": "startup"},
    {"company": "WorkOS", "ats": "ashby", "slug": "workos", "company_type": "startup"},
    {"company": "Plane", "ats": "ashby", "slug": "plane", "company_type": "startup"},
    {"company": "LiveKit", "ats": "ashby", "slug": "livekit", "company_type": "startup"},
    {"company": "Baseten", "ats": "ashby", "slug": "baseten", "company_type": "startup"},
    {"company": "Modal", "ats": "ashby", "slug": "modal", "company_type": "startup"},
    {"company": "Firecrawl", "ats": "ashby", "slug": "firecrawl", "company_type": "startup"},
    {"company": "ClickHouse", "ats": "ashby", "slug": "clickhouse", "company_type": "startup"},
    {"company": "Ramp", "ats": "ashby", "slug": "ramp", "company_type": "startup"},
    {"company": "Notion", "ats": "ashby", "slug": "notion", "company_type": "startup"},
    {"company": "Perplexity", "ats": "ashby", "slug": "perplexity", "company_type": "startup"},
    {"company": "Cohere", "ats": "ashby", "slug": "cohere", "company_type": "startup"},
    {"company": "Tailscale", "ats": "greenhouse", "slug": "tailscale", "company_type": "startup"},
    {"company": "Fireworks", "ats": "ashby", "slug": "fireworks", "company_type": "startup"},
    {"company": "Temporal", "ats": "ashby", "slug": "temporal", "company_type": "startup"},
    {"company": "Gusto", "ats": "greenhouse", "slug": "gusto", "company_type": "startup"},
    {"company": "Mercury", "ats": "greenhouse", "slug": "mercury", "company_type": "startup"},
    {"company": "Render", "ats": "ashby", "slug": "render", "company_type": "startup"},
    {"company": "Braintrust", "ats": "ashby", "slug": "braintrust", "company_type": "startup"},
    {"company": "Hex", "ats": "ashby", "slug": "hex", "company_type": "startup"},
    {"company": "Vanta", "ats": "ashby", "slug": "vanta", "company_type": "startup"},
    {"company": "Deepgram", "ats": "ashby", "slug": "deepgram", "company_type": "startup"},
    {"company": "Sentry", "ats": "ashby", "slug": "sentry", "company_type": "startup"},
    {"company": "Replit", "ats": "ashby", "slug": "replit", "company_type": "startup"},
    {"company": "LaunchDarkly", "ats": "greenhouse", "slug": "launchdarkly", "company_type": "startup"},
    {"company": "OpenRouter", "ats": "ashby", "slug": "openrouter", "company_type": "startup"},
    {"company": "AssemblyAI", "ats": "greenhouse", "slug": "assemblyai", "company_type": "startup"},
    {"company": "E2B", "ats": "ashby", "slug": "e2b", "company_type": "startup"},
    {"company": "Composio", "ats": "ashby", "slug": "composio", "company_type": "startup"},
    {"company": "Oyster", "ats": "ashby", "slug": "oyster", "company_type": "startup"},
    {"company": "Contentful", "ats": "greenhouse", "slug": "contentful", "company_type": "startup"},
    {"company": "Infisical", "ats": "ashby", "slug": "infisical", "company_type": "startup"},
    {"company": "Airtable", "ats": "greenhouse", "slug": "airtable", "company_type": "startup"},
    {"company": "Storyblok", "ats": "greenhouse", "slug": "storyblok", "company_type": "startup"},
    {"company": "Drata", "ats": "ashby", "slug": "drata", "company_type": "startup"},
    {"company": "HuggingFace", "ats": "workable", "slug": "huggingface", "company_type": "startup"},
    {"company": "Svix", "ats": "ashby", "slug": "svix", "company_type": "startup"},
    {"company": "Zapier", "ats": "ashby", "slug": "zapier", "company_type": "startup"},
    {"company": "Netlify", "ats": "greenhouse", "slug": "netlify", "company_type": "startup"},
    {"company": "Remote.com", "ats": "greenhouse", "slug": "remote", "company_type": "startup"},
    {"company": "Checkly", "ats": "ashby", "slug": "checkly", "company_type": "startup"},
    {"company": "Arcade", "ats": "ashby", "slug": "arcade", "company_type": "startup"},
    {"company": "Hightouch", "ats": "ashby", "slug": "hightouch", "company_type": "startup"},
    {"company": "Mastra", "ats": "ashby", "slug": "mastra", "company_type": "startup"},
    {"company": "Harvey", "ats": "ashby", "slug": "harvey", "company_type": "startup"},
    {"company": "Sierra", "ats": "ashby", "slug": "sierra", "company_type": "startup"},
    {"company": "Cognition", "ats": "ashby", "slug": "cognition", "company_type": "startup"},
    {"company": "Fivetran", "ats": "greenhouse", "slug": "fivetran", "company_type": "startup"},
    {"company": "Glean", "ats": "greenhouse", "slug": "gleanwork", "company_type": "startup"},
    {"company": "Factory", "ats": "ashby", "slug": "factory", "company_type": "startup"},
    {"company": "N8n", "ats": "ashby", "slug": "n8n", "company_type": "startup"},
    {"company": "Lovable", "ats": "ashby", "slug": "lovable", "company_type": "startup"},
    {"company": "Carta", "ats": "greenhouse", "slug": "carta", "company_type": "startup"},
    {"company": "CodeRabbit", "ats": "ashby", "slug": "coderabbit", "company_type": "startup"},
    {"company": "Clay", "ats": "ashby", "slug": "claylabs", "company_type": "startup"},
    {"company": "Pylon", "ats": "ashby", "slug": "pylon", "company_type": "startup"},
    {"company": "Attio", "ats": "ashby", "slug": "attio", "company_type": "startup"},
    {"company": "Coder", "ats": "ashby", "slug": "coder", "company_type": "startup"},
    {"company": "Greptile", "ats": "ashby", "slug": "greptile", "company_type": "startup"},
    {"company": "Axiom", "ats": "greenhouse", "slug": "axiom", "company_type": "startup"},
    {"company": "Webflow", "ats": "ashby", "slug": "webflow", "company_type": "startup"},
    {"company": "Partiful", "ats": "ashby", "slug": "partiful", "company_type": "startup"},
    {"company": "Pinecone", "ats": "ashby", "slug": "pinecone", "company_type": "startup"},
    {"company": "SigNoz", "ats": "ashby", "slug": "signoz", "company_type": "startup"},
    {"company": "Turbopuffer", "ats": "ashby", "slug": "turbopuffer", "company_type": "startup"},
    {"company": "Airbyte", "ats": "ashby", "slug": "airbyte", "company_type": "startup"},
    {"company": "MotherDuck", "ats": "ashby", "slug": "motherduck", "company_type": "startup"},
    {"company": "PlanetScale", "ats": "greenhouse", "slug": "planetscale", "company_type": "startup"},
    {"company": "Make", "ats": "greenhouse", "slug": "make", "company_type": "startup"},
    {"company": "Speakeasy", "ats": "ashby", "slug": "speakeasy", "company_type": "startup"},
    {"company": "Scalar", "ats": "ashby", "slug": "scalar", "company_type": "startup"},
    {"company": "LlamaIndex", "ats": "ashby", "slug": "llamaindex", "company_type": "startup"},
    {"company": "Ghost", "ats": "ashby", "slug": "ghost", "company_type": "startup"},
    {"company": "Plain", "ats": "ashby", "slug": "plain", "company_type": "startup"},
    {"company": "Unstructured", "ats": "ashby", "slug": "unstructured", "company_type": "startup"},
    {"company": "Poolside", "ats": "ashby", "slug": "poolside", "company_type": "startup"},
    {"company": "Depot", "ats": "ashby", "slug": "depot", "company_type": "startup"},
    {"company": "Lightdash", "ats": "ashby", "slug": "lightdash", "company_type": "startup"},
    {"company": "Neon", "ats": "ashby", "slug": "neon", "company_type": "startup"},
    {"company": "Weaviate", "ats": "ashby", "slug": "weaviate", "company_type": "startup"},
    {"company": "Brex", "ats": "greenhouse", "slug": "brex", "company_type": "startup"},
    {"company": "Figma", "ats": "greenhouse", "slug": "figma", "company_type": "startup"},
    {"company": "Cloudflare", "ats": "greenhouse", "slug": "cloudflare", "company_type": "mnc"},
    {"company": "Stripe", "ats": "greenhouse", "slug": "stripe", "company_type": "mnc"},
    # Digital product studios / agencies with verified live public ATS boards
    {"company": "YLD", "ats": "greenhouse", "slug": "yld", "company_type": "agency"},
    {"company": "Netguru", "ats": "workable", "slug": "netguru", "company_type": "agency"},
    {"company": "Equal Experts", "ats": "greenhouse", "slug": "equalexperts", "company_type": "agency"},
    {"company": "CI&T", "ats": "lever", "slug": "ciandt", "company_type": "agency"},
    {"company": "AKQA", "ats": "greenhouse", "slug": "akqa", "company_type": "agency"},
    {"company": "R/GA", "ats": "greenhouse", "slug": "rga", "company_type": "agency"},
    {"company": "Huge", "ats": "greenhouse", "slug": "hugeinc", "company_type": "agency"},
    {"company": "Devsquad", "ats": "workable", "slug": "devsquad", "company_type": "agency"},
)

# One-time setup bridge platforms (shown inside Pitch Agencies tab)
BRIDGE_PLATFORMS: tuple[dict[str, str], ...] = (
    {
        "name": "Uplers",
        "url": "https://www.uplers.com/talent/",
        "region": "US / UK / AU",
        "model": "Managed placement & remote FTE/contract",
        "note": "Strong bridge placing Indian engineers directly into US/UK/AU agencies & startups.",
    },
    {
        "name": "Flexiple",
        "url": "https://flexiple.com/freelancers",
        "region": "US / EU / Global",
        "model": "Vetted freelance & contract-to-hire",
        "note": "Tighter vetting, Western hourly/monthly rates, less bidding spam.",
    },
    {
        "name": "Supersourcing",
        "url": "https://supersourcing.com/",
        "region": "US / UK / Global",
        "model": "Vetted remote engineers for startups & agencies",
        "note": "Matches Indian devs with YC startups and funded product companies.",
    },
    {
        "name": "Arc.dev",
        "url": "https://arc.dev/for-developers",
        "region": "US / CA / EU",
        "model": "Remote FTE & vetted contract",
        "note": "Filterable by US/EU timezone overlap; great for Next.js/Node/AI builders.",
    },
    {
        "name": "Lemon.io",
        "url": "https://lemon.io/for-developers/",
        "region": "US / EU",
        "model": "Startup contractor matching",
        "note": "Matches vetted devs to early-stage startups within ~48h when slots open.",
    },
    {
        "name": "Weekday",
        "url": "https://www.weekday.works/",
        "region": "US / India YC",
        "model": "Reverse recruiting & YC startup feed",
        "note": "Popular with YC founders hiring India-based remote and hybrid engineers.",
    },
    {
        "name": "Cutshort",
        "url": "https://cutshort.io/",
        "region": "India / Global remote",
        "model": "Direct manager chat & startup roles",
        "note": "Skip spammy portals; message hiring managers directly.",
    },
    {
        "name": "Peerlist",
        "url": "https://peerlist.io/jobs",
        "region": "Global / India",
        "model": "Proof-of-work startup job board",
        "note": "Highlight flagship proof-of-work projects directly to founders.",
    },
)

# ---------------------------------------------------------------------------
# India Platform-Specific Queries
# ---------------------------------------------------------------------------

INDEED_QUERIES: tuple[dict[str, object], ...] = (
    {
        "code": "FS_SWE",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": '("Full Stack" OR "Full-Stack" OR "Software Engineer" OR "SDE 1" OR "SDE-1" OR "SDE I" OR "Product Engineer" OR "Founding Engineer" OR "Web Developer" OR MERN OR "AI Engineer") (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 200,
    },
    {
        "code": "FE_BE",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": '(Frontend OR "Front End" OR "Front-End" OR Backend OR "Back End" OR "UI Developer" OR "React Developer" OR "React.js Developer" OR "Next.js Developer" OR "Node.js Developer" OR "NestJS Developer") (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 200,
    },
    {
        "code": "CORE",
        "tiers": ("B", "C"),
        "role_track": "FullStack",
        "search_term": '("Full Stack" OR Frontend OR Backend OR "Software Engineer" OR "SDE 1" OR "React Developer" OR "Node.js Developer" OR "Web Developer" OR MERN) (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 150,
    },
)

GLASSDOOR_QUERIES: tuple[dict[str, object], ...] = (
    {
        "code": "FS",
        "tiers": ("CORE", "A", "B", "C"),
        "role_track": "FullStack",
        "search_term": "Full Stack Developer",
        "results_by_tier": {"CORE": 75, "A": 75, "B": 45, "C": 25},
    },
    {
        "code": "FE",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Frontend",
        "search_term": "Frontend Engineer",
        "results_by_tier": {"CORE": 75, "A": 75, "B": 45},
    },
    {
        "code": "BE",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Backend",
        "search_term": "Backend Engineer",
        "results_by_tier": {"CORE": 75, "A": 75, "B": 45},
    },
    {
        "code": "REACT",
        "tiers": ("CORE", "A"),
        "role_track": "Frontend",
        "search_term": "React Developer",
        "results_by_tier": {"CORE": 60, "A": 60},
    },
    {
        "code": "NODE",
        "tiers": ("CORE", "A"),
        "role_track": "Backend",
        "search_term": "Node.js Developer",
        "results_by_tier": {"CORE": 60, "A": 60},
    },
    {
        "code": "SWE",
        "tiers": ("C",),
        "role_track": "FullStack",
        "search_term": "Software Engineer React",
        "results_by_tier": {"C": 25},
    },
    {
        "code": "AI",
        "tiers": ("CORE", "A"),
        "role_track": "AI (FullStack)",
        "search_term": "AI Engineer",
        "results_by_tier": {"CORE": 50, "A": 40},
    },
    {
        "code": "PROD",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": "Product Engineer",
        "results_by_tier": {"CORE": 50, "A": 40},
    },
)

NAUKRI_QUERIES: tuple[dict[str, object], ...] = (
    {
        "code": "FS",
        "tiers": ("CORE", "A", "B", "C"),
        "role_track": "FullStack",
        "search_term": "Full Stack Developer",
        "results_by_tier": {"CORE": 100, "A": 100, "B": 60, "C": 30},
    },
    {
        "code": "FE",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Frontend",
        "search_term": "Frontend Engineer",
        "results_by_tier": {"CORE": 100, "A": 100, "B": 60},
    },
    {
        "code": "BE",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Backend",
        "search_term": "Backend Engineer",
        "results_by_tier": {"CORE": 100, "A": 100, "B": 60},
    },
    {
        "code": "SWE",
        "tiers": ("CORE", "A", "B", "C"),
        "role_track": "FullStack",
        "search_term": "Software Engineer",
        "results_by_tier": {"CORE": 100, "A": 100, "B": 60, "C": 30},
    },
    {
        "code": "REACT",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Frontend",
        "search_term": "React.js Developer",
        "results_by_tier": {"CORE": 60, "A": 60, "B": 40},
    },
    {
        "code": "NODE",
        "tiers": ("CORE", "A", "B"),
        "role_track": "Backend",
        "search_term": "Node.js Developer",
        "results_by_tier": {"CORE": 60, "A": 60, "B": 40},
    },
    {
        "code": "MERN",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": "MERN Stack Developer",
        "results_by_tier": {"CORE": 60, "A": 60},
    },
    {
        "code": "SDE1",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": "SDE 1",
        "results_by_tier": {"CORE": 40, "A": 40},
    },
    {
        "code": "AI",
        "tiers": ("CORE", "A"),
        "role_track": "AI (FullStack)",
        "search_term": "AI Engineer",
        "results_by_tier": {"CORE": 50, "A": 40},
    },
    {
        "code": "PROD",
        "tiers": ("CORE", "A"),
        "role_track": "FullStack",
        "search_term": "Product Engineer",
        "results_by_tier": {"CORE": 40, "A": 30},
    },
    {
        "code": "FOUND",
        "tiers": ("CORE",),
        "role_track": "FullStack",
        "search_term": "Founding Engineer",
        "results_by_tier": {"CORE": 30},
    },
)

HIRIST_QUERIES: tuple[dict[str, object], ...] = (
    {"code": "FS", "role_track": "FullStack", "search_term": "Full Stack", "results_wanted": 150},
    {"code": "FE", "role_track": "Frontend", "search_term": "Frontend", "results_wanted": 150},
    {"code": "BE", "role_track": "Backend", "search_term": "Backend", "results_wanted": 150},
    {"code": "REACT", "role_track": "Frontend", "search_term": "React", "results_wanted": 150},
    {"code": "NEXT", "role_track": "Frontend", "search_term": "Next.js", "results_wanted": 100},
    {"code": "NODE", "role_track": "Backend", "search_term": "Node.js", "results_wanted": 150},
    {"code": "TS", "role_track": "FullStack", "search_term": "TypeScript", "results_wanted": 150},
    {"code": "MERN", "role_track": "FullStack", "search_term": "MERN", "results_wanted": 100},
    {"code": "AI", "role_track": "AI (FullStack)", "search_term": "AI Engineer", "results_wanted": 100},
    {"code": "PROD", "role_track": "FullStack", "search_term": "Product Engineer", "results_wanted": 100},
    {"code": "FOUND", "role_track": "FullStack", "search_term": "Founding Engineer", "results_wanted": 80},
)

INSTAHYRE_QUERIES: tuple[dict[str, object], ...] = (
    {"code": "FS", "role_track": "FullStack", "search_term": "Full Stack", "results_wanted": 210},
    {"code": "FE", "role_track": "Frontend", "search_term": "Frontend Developer", "results_wanted": 210},
    {"code": "REACT", "role_track": "Frontend", "search_term": "React", "results_wanted": 210},
    {"code": "NEXT", "role_track": "Frontend", "search_term": "Next.js", "results_wanted": 175},
    {"code": "TS", "role_track": "FullStack", "search_term": "TypeScript", "results_wanted": 210},
    {"code": "NODE", "role_track": "Backend", "search_term": "Node.js", "results_wanted": 210},
    {"code": "NEST", "role_track": "Backend", "search_term": "NestJS", "results_wanted": 140},
    {"code": "EXPRESS", "role_track": "Backend", "search_term": "Express.js", "results_wanted": 175},
    {"code": "MERN", "role_track": "FullStack", "search_term": "MERN", "results_wanted": 140},
    {"code": "AI", "role_track": "AI (FullStack)", "search_term": "AI Engineer", "results_wanted": 140},
    {"code": "PROD", "role_track": "FullStack", "search_term": "Product Engineer", "results_wanted": 140},
    {"code": "FOUND", "role_track": "FullStack", "search_term": "Founding Engineer", "results_wanted": 100},
)

WELLFOUND_QUERIES: tuple[dict[str, object], ...] = (
    {"code": "FS", "role_track": "FullStack", "search_term": "full-stack-engineer", "results_wanted": 70},
    {"code": "FE", "role_track": "Frontend", "search_term": "frontend-engineer", "results_wanted": 70},
    {"code": "BE", "role_track": "Backend", "search_term": "backend-engineer", "results_wanted": 70},
    {"code": "AI", "role_track": "AI (FullStack)", "search_term": "ai-engineer", "results_wanted": 70},
    {"code": "SWE", "role_track": "FullStack", "search_term": "software-engineer", "results_wanted": 70},
)

LINKEDIN_QUERIES: tuple[dict[str, object], ...] = (
    {
        "code": "FS",
        "role_track": "FullStack",
        "search_term": '("Full Stack" OR "Full-Stack" OR "Product Engineer" OR "Founding Engineer") (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 250,
    },
    {
        "code": "FE",
        "role_track": "Frontend",
        "search_term": '(Frontend OR "Front End" OR "Front-End" OR "UI Developer" OR "React Developer" OR "Next.js Developer") (React OR "Next.js" OR TypeScript)',
        "results_wanted": 250,
    },
    {
        "code": "BE",
        "role_track": "Backend",
        "search_term": '(Backend OR "Back End" OR "Back-End" OR "Node.js" OR NestJS) ("Node.js" OR NestJS OR Express OR TypeScript)',
        "results_wanted": 250,
    },
    {
        "code": "SWE",
        "role_track": "FullStack",
        "search_term": '("Software Engineer" OR "Software Developer" OR "SDE 1" OR "SDE-1" OR "SDE I") (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 250,
    },
    {
        "code": "STACK",
        "role_track": "FullStack",
        "search_term": "React TypeScript Node.js",
        "results_wanted": 200,
    },
    {
        "code": "MERN",
        "role_track": "FullStack",
        "search_term": 'MERN OR "Next.js" OR NestJS',
        "results_wanted": 150,
    },
    {
        "code": "AI",
        "role_track": "AI (FullStack)",
        "search_term": '("AI Engineer" OR "Full-Stack AI" OR "Full Stack AI" OR "Applied AI" OR "Agentic") (React OR "Next.js" OR TypeScript OR "Node.js" OR NestJS)',
        "results_wanted": 150,
    },
    {
        "code": "TS",
        "role_track": "FullStack",
        "search_term": 'TypeScript (React OR "Next.js" OR "Node.js" OR NestJS)',
        "results_wanted": 150,
    },
)
LINKEDIN_CORE_HUB_CODES: tuple[str, ...] = ("BLR", "GUR", "HYD", "PUN")
LINKEDIN_HUB_QUERY_CODES: tuple[str, ...] = ("FS", "FE", "BE")

# Optional international remote LinkedIn guest pools (only used when --with-linkedin is passed).
LINKEDIN_INTL_POOLS: tuple[tuple[str, str, bool, tuple[str, ...]], ...] = (
    ("WORLD", "Worldwide", True, ("FS", "AI", "FE", "BE")),
    ("UKR", "United Kingdom", True, ("FS", "AI")),
    ("EUR", "European Union", True, ("FS", "AI")),
    ("USR", "United States", True, ("FS", "AI")),
    ("UAE", "United Arab Emirates", False, ("FS", "FE", "BE")),
    ("SGP", "Singapore", False, ("FS", "AI")),
)

LINKEDIN_GUEST_HOSTS: tuple[str, ...] = (
    "ca.linkedin.com",
    "uk.linkedin.com",
    "in.linkedin.com",
    "au.linkedin.com",
    "sg.linkedin.com",
    "ae.linkedin.com",
    "ie.linkedin.com",
    "nz.linkedin.com",
    "de.linkedin.com",
    "fr.linkedin.com",
    "nl.linkedin.com",
    "es.linkedin.com",
    "it.linkedin.com",
    "se.linkedin.com",
    "ch.linkedin.com",
    "be.linkedin.com",
    "dk.linkedin.com",
    "no.linkedin.com",
    "fi.linkedin.com",
    "pl.linkedin.com",
    "za.linkedin.com",
    "br.linkedin.com",
    "mx.linkedin.com",
    "www.linkedin.com",
)

# Rate-limit protection settings.
JITTER_RANGE_SEC: tuple[float, float] = (1.8, 4.2)
NAUKRI_CELL_JITTER_SEC: tuple[float, float] = (4.0, 8.0)
NAUKRI_DETAIL_JITTER_SEC: tuple[float, float] = (1.2, 2.5)
NAUKRI_DETAIL_MAX_CONSECUTIVE_MISSES: int = 5
RETRY_BACKOFF_BASE_SEC: float = 4.0
MAX_RETRIES_PER_CELL: int = 2
DEFAULT_HOURS_OLD: int = 168  # 7 days
JD_TRUNCATE_CHARS: int = 3500
CACHE_TTL_DAYS: int = 30

# LinkedIn guest pacing (account-safe cookie-free ONLY)
LINKEDIN_SEARCH_JITTER_SEC: tuple[float, float] = (2.5, 4.5)
LINKEDIN_DETAIL_JITTER_SEC: tuple[float, float] = (1.2, 2.4)
LINKEDIN_GUEST_MIN_BACKOFF_SEC: float = 15.0
LINKEDIN_GUEST_MAX_BACKOFF_SEC: float = 60.0
LINKEDIN_GUEST_MAX_CONSECUTIVE_429: int = 6
LINKEDIN_GUEST_RESULT_CEILING: int = 1000
LINKEDIN_VOYAGER_PAGE_SIZE: int = 25
LINKEDIN_SESSION_FILE = DATA_DIR / "linkedin_session.json"

# LinkedIn Posts (logged-in persistent local profile, strictly read-only, zero post cap)
LINKEDIN_POSTS_PROFILE_DIR = DATA_DIR / "linkedin_posts_profile"
LINKEDIN_POSTS_SCROLL_JITTER_SEC: tuple[float, float] = (1.6, 3.2)
LINKEDIN_POSTS_IDLE_SCROLLS: int = 8
LINKEDIN_POSTS_STALE_STREAK: int = 12
LINKEDIN_POSTS_QUERIES: tuple[dict[str, str], ...] = (
    {
        "code": "FS",
        "role_track": "FullStack",
        "search_term": "hiring full stack react typescript",
    },
    {
        "code": "FE",
        "role_track": "Frontend",
        "search_term": "hiring frontend react next.js",
    },
    {
        "code": "BE",
        "role_track": "Backend",
        "search_term": "hiring backend engineer node.js",
    },
    {
        "code": "BE_TS",
        "role_track": "Backend",
        "search_term": "hiring node.js typescript backend",
    },
    {
        "code": "SWE",
        "role_track": "FullStack",
        "search_term": "hiring software engineer typescript react",
    },
    {
        "code": "AI",
        "role_track": "AI (FullStack)",
        "search_term": "hiring ai engineer typescript",
    },
    {
        "code": "REM_MAIL",
        "role_track": "FullStack",
        "search_term": "hiring remote full stack send resume",
    },
)


@dataclass(frozen=True)
class RunConfig:
    sites: tuple[str, ...] = DEFAULT_SITES
    location_codes: tuple[str, ...] | None = None
    query_codes: tuple[str, ...] | None = None
    hours_old: int = DEFAULT_HOURS_OLD
    results_per_cell: int | None = None
    proxies: tuple[str, ...] = ()
    skip_mx: bool = False
    dry_run: bool = False
    max_cells: int | None = None
    linkedin_transport: str = "guest"
    linkedin_cookies_file: str = ""
    market_scope: str = "all"  # all | intl | india
    include_linkedin: bool = False
    include_linkedin_posts: bool = False
    linkedin_posts_headed: bool = False
