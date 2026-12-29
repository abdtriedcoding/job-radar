import * as React from "react";
import { Check, Copy, ExternalLink, Mail, Trash2, Calendar } from "lucide-react";
import type { AgencyRecord, CandidateIdentity, JobRecord } from "../types";
import {
  buildGmailComposeUrl,
  contactStatus,
  formatEligibility,
  formatShortDate,
  isVerifiedEmail,
  plusDays,
  safeUrl,
  scoreOf,
} from "../lib/utils";
import { Drawer, ConfirmDialog } from "./ui/drawer";
import { Button } from "./ui/button";
import { Badge } from "./ui/badge";

interface JobDrawerProps {
  job: JobRecord | null;
  candidate?: CandidateIdentity;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onPatch: (id: number, patch: Partial<JobRecord>) => Promise<void>;
  onCopy: (text: string, label: string) => void;
  busy: boolean;
}

export function JobDetailDrawer({
  job,
  candidate,
  open,
  onOpenChange,
  onPatch,
  onCopy,
  busy,
}: JobDrawerProps) {
  const [notes, setNotes] = React.useState("");
  const [followup, setFollowup] = React.useState("");
  const [outcome, setOutcome] = React.useState("");
  const [confirmRemove, setConfirmRemove] = React.useState(false);

  React.useEffect(() => {
    if (job) {
      setNotes(job.notes || "");
      setFollowup(String(job.followup_at || "").slice(0, 10));
      setOutcome(job.outcome || "");
    }
  }, [job]);

  if (!job) return null;

  const applyUrl = safeUrl(job.job_url_direct) || safeUrl(job.job_url);
  const boardUrl = safeUrl(job.job_url);
  const cs = contactStatus(job);
  const verified = isVerifiedEmail(job);
  const showEmail = job.primary_email && job.email_source !== "INFERRED_MX_VALID";
  const dirty =
    notes !== (job.notes || "") ||
    followup !== String(job.followup_at || "").slice(0, 10) ||
    outcome !== (job.outcome || "");

  return (
    <>
      <Drawer
        open={open}
        onOpenChange={onOpenChange}
        title={job.title}
        subtitle={
          <>
            <span className="font-medium text-slate-700">{job.company}</span>
            {job.location && <span>· {job.location}</span>}
            <span className="font-mono tabular-nums">· Score {scoreOf(job)}</span>
            {job.resume_variant && <span>· CV: {job.resume_variant}</span>}
          </>
        }
        footer={
          <>
            <Button
              variant="destructive-outline"
              size="sm"
              onClick={() => setConfirmRemove(true)}
              disabled={busy}
            >
              <Trash2 className="h-3.5 w-3.5" />
              Remove
            </Button>
            <div className="flex items-center gap-2">
              {job.status !== "applied" && (
                <Button
                  variant="secondary"
                  size="sm"
                  loading={busy}
                  onClick={() => onPatch(job.id, { status: "applied" })}
                >
                  Mark applied
                </Button>
              )}
              <Button
                variant="primary"
                size="sm"
                loading={busy}
                disabled={!dirty}
                onClick={() =>
                  onPatch(job.id, { notes, followup_at: followup, outcome })
                }
              >
                Save changes
              </Button>
            </div>
          </>
        }
      >
        {/* Top quick facts */}
        <section className="flex flex-wrap items-center gap-2">
          <Badge tone={job.status === "applied" ? "ok" : "neutral"}>
            {job.status === "applied" ? "Applied" : job.status}
          </Badge>
          {job.site && <Badge tone="neutral">{job.site}</Badge>}
          {job.company_type && job.company_type !== "unknown" && (
            <Badge tone="neutral">{job.company_type}</Badge>
          )}
          {job.salary_text && <Badge tone="accent">{job.salary_text}</Badge>}
          {job.work_eligibility && (
            <Badge tone="neutral">{formatEligibility(job.work_eligibility)}</Badge>
          )}
          {job.date_posted && (
            <span className="text-[12px] font-mono text-slate-500 ml-auto">
              Posted {formatShortDate(job.date_posted)}
            </span>
          )}
        </section>

        {/* Primary apply links */}
        <section className="flex flex-wrap items-center gap-2">
          {applyUrl && (
            <Button variant="primary" size="md" asChild>
              <a href={applyUrl} target="_blank" rel="noopener noreferrer">
                <ExternalLink className="h-3.5 w-3.5" />
                Apply on site
              </a>
            </Button>
          )}
          {boardUrl && boardUrl !== applyUrl && (
            <Button variant="secondary" size="md" asChild>
              <a href={boardUrl} target="_blank" rel="noopener noreferrer">
                Board link
              </a>
            </Button>
          )}
          {job.resume_pdf && (
            <span className="text-[12px] text-slate-500 ml-auto font-mono truncate max-w-[220px]">
              {job.resume_pdf}
            </span>
          )}
        </section>

        {/* Fit summary */}
        {job.why_fits && (
          <section className="rounded-md border border-slate-200 bg-slate-50/70 p-3.5">
            <h4 className="text-[12px] font-semibold text-slate-700">Why it fits</h4>
            <p className="mt-1 text-[13px] leading-relaxed text-slate-700">
              {job.why_fits}
            </p>
          </section>
        )}

        {/* Outreach & contact */}
        <section className="border-t border-slate-200 pt-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-[12px] font-semibold text-slate-700">Contact & outreach</h4>
            <Badge
              tone={
                cs.tone === "ok"
                  ? "ok"
                  : cs.tone === "draft"
                  ? "accent"
                  : cs.tone === "bad"
                  ? "bad"
                  : cs.tone === "warn"
                  ? "warn"
                  : "neutral"
              }
            >
              {cs.label}
            </Badge>
          </div>
          {showEmail ? (
            <div className="flex items-center justify-between gap-2 rounded-md border border-slate-200 px-3 py-2">
              <span className="font-mono text-[12.5px] text-slate-800 truncate">
                {job.primary_email}
              </span>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onCopy(job.primary_email, "Email copied")}
              >
                <Copy className="h-3.5 w-3.5" />
                Copy
              </Button>
            </div>
          ) : (
            <p className="text-[13px] text-slate-500">
              No verified hiring email stored. Use the application link above or research the recruiter manually.
            </p>
          )}
          {verified && (
            <div className="flex flex-wrap items-center gap-2">
              {!job.email_sent && (
                <Button variant="secondary" size="sm" asChild>
                  <a
                    href={safeUrl(job.gmail_draft_url) || buildGmailComposeUrl(job, candidate)}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <Mail className="h-3.5 w-3.5" />
                    {job.gmail_draft_url ? "Open Gmail draft" : "Compose in Gmail"}
                  </a>
                </Button>
              )}
              <Button
                variant="ghost"
                size="sm"
                loading={busy}
                onClick={() =>
                  onPatch(job.id, {
                    email_sent: !job.email_sent,
                    followup_at: !job.email_sent
                      ? job.followup_at || plusDays(4)
                      : job.followup_at,
                  })
                }
              >
                <Check className="h-3.5 w-3.5" />
                {job.email_sent ? "Unmark sent" : "Mark sent"}
              </Button>
            </div>
          )}
        </section>

        {/* Tracking fields */}
        <section className="border-t border-slate-200 pt-4 space-y-3">
          <h4 className="text-[12px] font-semibold text-slate-700">Tracking</h4>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="block space-y-1">
              <span className="text-[12px] text-slate-500">Follow-up date</span>
              <div className="flex items-center gap-1.5">
                <input
                  type="date"
                  value={followup}
                  onChange={(e) => setFollowup(e.target.value)}
                  className="h-8 w-full rounded-md border border-slate-200 bg-white px-2.5 text-[12.5px] font-mono text-slate-900 focus:border-[#0f766e] focus:outline-none"
                />
                <Button
                  variant="secondary"
                  size="sm"
                  type="button"
                  onClick={() => setFollowup(plusDays(4))}
                  title="Set follow-up 4 days from today"
                >
                  <Calendar className="h-3.5 w-3.5" />
                  +4d
                </Button>
              </div>
            </label>
            <label className="block space-y-1">
              <span className="text-[12px] text-slate-500">Outcome</span>
              <select
                value={outcome}
                onChange={(e) => setOutcome(e.target.value)}
                className="h-8 w-full rounded-md border border-slate-200 bg-white px-2.5 text-[12.5px] text-slate-900 focus:border-[#0f766e] focus:outline-none"
              >
                <option value="">None</option>
                <option value="replied">Replied</option>
                <option value="interview">Interview</option>
                <option value="offer">Offer</option>
                <option value="bounced">Bounced</option>
                <option value="rejected_after_apply">Rejected after apply</option>
              </select>
            </label>
          </div>
          <label className="block space-y-1">
            <span className="text-[12px] text-slate-500">Notes</span>
            <textarea
              rows={3}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="Add recruiter reply, referral, or interview notes…"
              className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-[13px] text-slate-900 placeholder:text-slate-400 focus:border-[#0f766e] focus:outline-none resize-y"
            />
          </label>
        </section>

        {/* Full description */}
        <section className="border-t border-slate-200 pt-4 space-y-2">
          <h4 className="text-[12px] font-semibold text-slate-700">Job description</h4>
          <div className="whitespace-pre-wrap text-[13px] leading-relaxed text-slate-600 rounded-md border border-slate-200 bg-slate-50/40 p-3.5 max-h-[360px] overflow-y-auto">
            {job.description || "No description stored for this role."}
          </div>
        </section>
      </Drawer>

      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title="Remove this job from queue?"
        description={`"${job.title}" at ${job.company} will be moved to rejected and hidden from your active queue.`}
        confirmLabel="Remove job"
        loading={busy}
        onConfirm={async () => {
          await onPatch(job.id, { status: "rejected" });
          setConfirmRemove(false);
          onOpenChange(false);
        }}
      />
    </>
  );
}

interface AgencyDrawerProps {
  agency: AgencyRecord | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onPatch: (id: number, patch: Partial<AgencyRecord>) => Promise<void>;
  onCopy: (text: string, label: string) => void;
  busy: boolean;
}

export function AgencyDetailDrawer({
  agency,
  open,
  onOpenChange,
  onPatch,
  onCopy,
  busy,
}: AgencyDrawerProps) {
  const [notes, setNotes] = React.useState("");
  const [followup, setFollowup] = React.useState("");
  const [outcome, setOutcome] = React.useState("");

  React.useEffect(() => {
    if (agency) {
      setNotes(agency.notes || "");
      setFollowup(String(agency.followup_at || "").slice(0, 10));
      setOutcome(agency.outcome || "");
    }
  }, [agency]);

  if (!agency) return null;

  const siteUrl = safeUrl(agency.careers_url || agency.website);
  const fullPitch = `Subject: ${agency.pitch_subject}\n\n${agency.pitch_body}`;
  const dirty =
    notes !== (agency.notes || "") ||
    followup !== String(agency.followup_at || "").slice(0, 10) ||
    outcome !== (agency.outcome || "");

  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title={agency.name}
      subtitle={
        <>
          <span>{[agency.city, agency.country].filter(Boolean).join(", ")}</span>
          {agency.region_currency && <span className="font-mono">· {agency.region_currency}</span>}
          {agency.size_band && <span>· {agency.size_band} devs</span>}
        </>
      }
      footer={
        <>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => onCopy(fullPitch, "Cold pitch copied")}
          >
            <Copy className="h-3.5 w-3.5" />
            Copy pitch
          </Button>
          <div className="flex items-center gap-2">
            {agency.status !== "pitched" && (
              <Button
                variant="secondary"
                size="sm"
                loading={busy}
                onClick={() =>
                  onPatch(agency.id, { status: "pitched", followup_at: plusDays(5) })
                }
              >
                Mark pitched
              </Button>
            )}
            <Button
              variant="primary"
              size="sm"
              loading={busy}
              disabled={!dirty}
              onClick={() =>
                onPatch(agency.id, { notes, followup_at: followup, outcome })
              }
            >
              Save changes
            </Button>
          </div>
        </>
      }
    >
      <section className="flex flex-wrap items-center gap-2">
        <Badge tone={agency.status === "replied" ? "ok" : agency.status === "pitched" ? "accent" : "neutral"}>
          {agency.status}
        </Badge>
        {agency.ats_hint && <Badge tone="neutral">ATS: {agency.ats_hint}</Badge>}
        {(agency.stack_tags || []).slice(0, 5).map((t) => (
          <Badge key={t} tone="neutral">
            {t}
          </Badge>
        ))}
      </section>

      {siteUrl && (
        <section className="flex flex-wrap items-center gap-2">
          <Button variant="primary" size="md" asChild>
            <a href={siteUrl} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="h-3.5 w-3.5" />
              Open site & careers
            </a>
          </Button>
          {agency.gmail_draft_url && (
            <Button variant="secondary" size="md" asChild>
              <a href={safeUrl(agency.gmail_draft_url)} target="_blank" rel="noopener noreferrer">
                <Mail className="h-3.5 w-3.5" />
                Open Gmail draft
              </a>
            </Button>
          )}
        </section>
      )}

      {agency.why_good_fit && (
        <section className="rounded-md border border-slate-200 bg-slate-50/70 p-3.5">
          <h4 className="text-[12px] font-semibold text-slate-700">Why good fit</h4>
          <p className="mt-1 text-[13px] leading-relaxed text-slate-700">
            {agency.why_good_fit}
          </p>
        </section>
      )}

      <section className="border-t border-slate-200 pt-4 space-y-2.5">
        <h4 className="text-[12px] font-semibold text-slate-700">Contact</h4>
        {agency.primary_email ? (
          <div className="flex items-center justify-between gap-2 rounded-md border border-slate-200 px-3 py-2">
            <div className="min-w-0">
              <div className="font-mono text-[12.5px] text-slate-800 truncate">
                {agency.primary_email}
              </div>
              {agency.contact_name && (
                <div className="text-[12px] text-slate-500">
                  {agency.contact_name}
                  {agency.contact_role ? ` · ${agency.contact_role}` : ""}
                </div>
              )}
            </div>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onCopy(agency.primary_email, "Email copied")}
            >
              <Copy className="h-3.5 w-3.5" />
              Copy
            </Button>
          </div>
        ) : (
          <p className="text-[13px] text-slate-500">
            No published hiring email found yet.
          </p>
        )}
      </section>

      <section className="border-t border-slate-200 pt-4 space-y-2">
        <h4 className="text-[12px] font-semibold text-slate-700">Cold pitch draft</h4>
        <textarea
          readOnly
          rows={7}
          value={fullPitch}
          className="w-full rounded-md border border-slate-200 bg-slate-50/50 px-3 py-2 font-mono text-[12px] leading-relaxed text-slate-700 focus:outline-none"
        />
      </section>

      <section className="border-t border-slate-200 pt-4 space-y-3">
        <h4 className="text-[12px] font-semibold text-slate-700">Tracking</h4>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <label className="block space-y-1">
            <span className="text-[12px] text-slate-500">Follow-up date</span>
            <input
              type="date"
              value={followup}
              onChange={(e) => setFollowup(e.target.value)}
              className="h-8 w-full rounded-md border border-slate-200 bg-white px-2.5 text-[12.5px] font-mono text-slate-900 focus:border-[#0f766e] focus:outline-none"
            />
          </label>
          <label className="block space-y-1">
            <span className="text-[12px] text-slate-500">Outcome</span>
            <input
              type="text"
              value={outcome}
              onChange={(e) => setOutcome(e.target.value)}
              placeholder="replied, interview, bounced…"
              className="h-8 w-full rounded-md border border-slate-200 bg-white px-2.5 text-[12.5px] text-slate-900 focus:border-[#0f766e] focus:outline-none"
            />
          </label>
        </div>
        <label className="block space-y-1">
          <span className="text-[12px] text-slate-500">Notes</span>
          <textarea
            rows={3}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-[13px] text-slate-900 focus:border-[#0f766e] focus:outline-none resize-y"
          />
        </label>
      </section>
    </Drawer>
  );
}
