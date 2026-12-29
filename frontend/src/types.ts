export type MarketType = "intl_remote" | "agency" | "india_backup" | string;
export type JobStatus = "new" | "shortlisted" | "watch" | "applied" | "skipped" | "rejected";
export type AgencyStatus = "to_pitch" | "pitched" | "replied" | "interview" | "skip";

export interface JobRecord {
  id: number;
  board_job_id: string;
  site: string;
  title: string;
  company: string;
  location: string;
  is_remote: boolean;
  date_posted: string;
  salary_text: string;
  salary_min_usd: number | null;
  salary_max_usd: number | null;
  currency: string;
  country: string;
  market: MarketType;
  company_type: string;
  work_eligibility: string;
  visa_contract_type: string;
  timezone_req: string;
  legacy_source: string;
  role_track: string;
  description: string;
  heuristic_score: number;
  primary_email: string;
  email_source: string;
  email_verified_status: string;
  mx_valid: boolean;
  contact_context: string;
  job_url: string;
  job_url_direct: string;
  status: JobStatus;
  run_date: string;
  llm_score: number | null;
  verdict: string;
  resume_variant: string;
  resume_pdf: string;
  why_fits: string;
  reject_reason: string;
  blocker_tag: string;
  email_subject: string;
  email_body: string;
  email_sent: boolean;
  email_sent_at: string;
  notes: string;
  applied_at: string;
  gmail_draft_id: string;
  gmail_draft_url: string;
  draft_staged_at: string;
  followup_at: string;
  outcome: string;
  outcome_at: string;
}

export interface AgencyRecord {
  id: number;
  name: string;
  website: string;
  domain: string;
  country: string;
  city: string;
  region_currency: string;
  size_band: string;
  stack_tags: string[];
  careers_url: string;
  ats_hint: string;
  ats_slug: string;
  primary_email: string;
  email_source: string;
  contact_name: string;
  contact_role: string;
  contact_linkedin: string;
  why_good_fit: string;
  pitch_subject: string;
  pitch_body: string;
  gmail_draft_id?: string;
  gmail_draft_url: string;
  status: AgencyStatus;
  followup_at: string;
  pitched_at: string;
  outcome: string;
  notes: string;
  verified_at: string;
}

export interface DailySummary {
  run_date: string;
  sweeps: number;
  raw_scraped: number;
  duplicates_skipped: number;
  filtered_out: number;
  net_new: number;
  apply_count: number;
  watch_count: number;
  finalized_total: number;
  pending_new: number;
  discarded_llm: number;
  legacy_imported: number;
}

export interface SweepRun {
  id: number;
  run_tag: string;
  run_date: string;
  sites: string[];
  cells_run: number;
  raw_scraped: number;
  duplicates_skipped: number;
  filtered_out: number;
  net_new: number;
}

export interface BridgePlatform {
  name: string;
  region: string;
  model: string;
  note: string;
  url: string;
}

export interface AnswerEntry {
  label: string;
  value: string;
}

export interface CandidateIdentity {
  name: string;
  email: string;
  phone?: string;
  city_short?: string;
  portfolio_url?: string;
}

export interface DashboardState {
  runs: SweepRun[];
  daily_summary: DailySummary[];
  jobs: JobRecord[];
  agencies: AgencyRecord[];
  bridges: BridgePlatform[];
  answers_bank: AnswerEntry[];
  candidate?: CandidateIdentity;
}

export type NavView =
  | "intl"
  | "agencies"
  | "india"
  | "followup"
  | "applied"
  | "runs"
  | "answers";
