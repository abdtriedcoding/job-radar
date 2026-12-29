"""Normalized data models used across scraping, filtering, storage, and export."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class RawJob:
    """Normalized representation of a single scraped job row."""

    site: str
    board_job_id: str
    title: str
    company: str
    location: str
    is_remote: bool
    date_posted: str
    job_url: str
    job_url_direct: str
    company_url: str
    company_url_direct: str
    description: str
    salary_text: str
    salary_source: str = ""
    experience_range: str = ""
    skills: list[str] = field(default_factory=list)
    emails_from_board: list[str] = field(default_factory=list)
    search_pool: str = ""
    role_track: str = ""
    dedupe_key: str = ""
    # Job Radar v2 market / eligibility metadata
    market: str = "india_backup"  # intl_remote | agency | india_backup
    country: str = ""
    currency: str = ""
    source_priority: int = 1
    max_age_override_days: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FilterResult:
    """Deterministic filter verdict and extracted signals for a job."""

    passed: bool
    reject_reason: str | None = None
    matched_keywords: list[str] = field(default_factory=list)
    exp_years_min: float | None = None
    exp_years_max: float | None = None
    exp_snippet: str = ""
    negative_signals: list[str] = field(default_factory=list)
    heuristic_score: int = 0
    clean_description: str = ""
    # Job Radar v2 classification metadata
    market: str = "india_backup"
    company_type: str = "unknown"  # startup | agency | mnc | unknown
    country: str = ""
    currency: str = ""
    salary_min_usd: float | None = None
    salary_max_usd: float | None = None
    work_eligibility: str = ""  # worldwide_remote | india_eligible_remote | geo_restricted_remote | relocation_sponsored | relocation_visa_unspecified | india_remote | india_hub
    visa_contract_type: str = ""  # eor | contractor | fulltime | sponsorship | unknown
    timezone_req: str = ""


@dataclass
class ContactEnrichment:
    """Extracted or MX-verified inferred HR/founder contact metadata."""

    primary_email: str
    all_emails: list[str] = field(default_factory=list)
    email_source: str = "NONE"  # JD_EXTRACTED | SITE_HR_EXTRACTED | WEB_HR_FOUND | INFERRED_MX_VALID | INFERRED_UNVERIFIED | NONE
    company_domain: str = ""
    mx_valid: bool = False
    mx_records: list[str] = field(default_factory=list)
    inferred_candidates: list[str] = field(default_factory=list)
    contact_context: str = ""
    email_verified_status: str = "none"  # verified | guessed | bounced | none
