import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import type { JobRecord, AgencyRecord } from "../types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export const VERIFIED_SOURCES = new Set([
  "JD_EXTRACTED",
  "SITE_HR_EXTRACTED",
  "WEB_HR_FOUND",
  "SITE_CONTACT_EXTRACTED",
]);

export function safeUrl(u: string | null | undefined): string {
  const s = String(u || "").trim();
  return /^https?:\/\//i.test(s) ? s : "";
}

export function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate()
  ).padStart(2, "0")}`;
}

export function plusDays(n: number): string {
  const d = new Date(Date.now() + n * 86400000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate()
  ).padStart(2, "0")}`;
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const s = String(iso).slice(0, 10);
  const parts = s.split("-");
  if (parts.length !== 3) return s;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const m = months[Number(parts[1]) - 1];
  return m ? `${m} ${Number(parts[2])}` : s;
}

export function scoreOf(j: JobRecord): number {
  return j.llm_score ?? j.heuristic_score ?? 0;
}

export function isVerifiedEmail(j: JobRecord): boolean {
  return VERIFIED_SOURCES.has(j.email_source) && Boolean(j.primary_email) && j.outcome !== "bounced";
}

export function isVerifiedAgencyEmail(a: AgencyRecord): boolean {
  return Boolean(a.primary_email) && VERIFIED_SOURCES.has(a.email_source) && a.outcome !== "bounced";
}

export function isFollowupDue(j: JobRecord): boolean {
  if (!j.followup_at || !j.email_sent || j.outcome === "bounced") return false;
  return String(j.followup_at).slice(0, 10) <= todayIso();
}

export function buildGmailComposeUrl(
  j: JobRecord,
  candidate?: { name?: string; email?: string }
): string {
  if (!j.primary_email) return "";
  const params = new URLSearchParams({
    view: "cm",
    fs: "1",
    to: j.primary_email,
    su:
      j.email_subject ||
      `Application - ${j.title || ""}${candidate?.name ? ` | ${candidate.name}` : ""}`,
    body: j.email_body || "",
  });
  if (candidate?.email) {
    params.set("authuser", candidate.email);
  }
  return `https://mail.google.com/mail/?${params.toString()}`;
}

export function contactStatus(j: JobRecord): {
  label: string;
  tone: "ok" | "draft" | "warn" | "bad" | "muted";
} {
  if (j.outcome === "bounced") return { label: "Bounced", tone: "bad" };
  if (j.email_sent)
    return {
      label: j.followup_at ? `Sent · FU ${formatShortDate(j.followup_at)}` : "Sent",
      tone: "ok",
    };
  if (j.gmail_draft_id || j.gmail_draft_url) return { label: "Draft ready", tone: "draft" };
  if (isVerifiedEmail(j)) return { label: "Verified", tone: "ok" };
  if (j.email_source === "INFERRED_MX_VALID") return { label: "Unverified guess", tone: "warn" };
  return { label: "No email", tone: "muted" };
}

export function jobEmailState(j: JobRecord): {
  label: string;
  tooltip: string;
  rank: number;
  className: string;
} {
  if (j.outcome === "bounced") {
    return {
      label: "Bounced",
      tooltip: j.primary_email ? `Bounced: ${j.primary_email}` : "Email bounced",
      rank: 3,
      className: "border-red-200 bg-red-50 text-red-700",
    };
  }
  if (j.email_sent) {
    const dt = j.email_sent_at ? ` (${formatShortDate(j.email_sent_at)})` : "";
    return {
      label: "Sent",
      tooltip: j.primary_email ? `Sent to ${j.primary_email}${dt}` : `Email sent${dt}`,
      rank: 4,
      className: "border-emerald-200 bg-emerald-50 text-emerald-700",
    };
  }
  if (j.gmail_draft_id || j.gmail_draft_url) {
    return {
      label: "Draft",
      tooltip: j.primary_email ? `Draft ready for ${j.primary_email}` : "Gmail draft staged",
      rank: 2,
      className: "border-teal-200 bg-teal-50 text-[#0f766e]",
    };
  }
  if (isVerifiedEmail(j)) {
    return {
      label: "Not sent",
      tooltip: `Verified email ready: ${j.primary_email}`,
      rank: 1,
      className: "border-amber-200 bg-amber-50 text-amber-800",
    };
  }
  return {
    label: "No email",
    tooltip:
      j.email_source === "INFERRED_MX_VALID"
        ? `Unverified guess only (${j.primary_email || "none"})`
        : "No verified email found",
    rank: 0,
    className: "border-slate-200 bg-slate-50 text-slate-500",
  };
}

export function agencyEmailState(a: AgencyRecord): {
  label: string;
  tooltip: string;
  rank: number;
  className: string;
} {
  if (a.outcome === "bounced") {
    return {
      label: "Bounced",
      tooltip: a.primary_email ? `Bounced: ${a.primary_email}` : "Email bounced",
      rank: 3,
      className: "border-red-200 bg-red-50 text-red-700",
    };
  }
  if (a.status === "replied" || a.status === "interview") {
    return {
      label: "Replied",
      tooltip: a.primary_email ? `Reply from ${a.primary_email}` : "Agency replied",
      rank: 5,
      className: "border-emerald-200 bg-emerald-50 text-emerald-700",
    };
  }
  if (a.status === "pitched") {
    const dt = a.pitched_at ? ` (${formatShortDate(a.pitched_at)})` : "";
    return {
      label: "Sent",
      tooltip: a.primary_email ? `Pitched ${a.primary_email}${dt}` : `Pitched${dt}`,
      rank: 4,
      className: "border-emerald-200 bg-emerald-50 text-emerald-700",
    };
  }
  if (a.gmail_draft_id || a.gmail_draft_url) {
    return {
      label: "Draft",
      tooltip: a.primary_email ? `Draft ready for ${a.primary_email}` : "Gmail draft staged",
      rank: 2,
      className: "border-teal-200 bg-teal-50 text-[#0f766e]",
    };
  }
  if (isVerifiedAgencyEmail(a)) {
    return {
      label: "Not sent",
      tooltip: `Verified email ready: ${a.primary_email}`,
      rank: 1,
      className: "border-amber-200 bg-amber-50 text-amber-800",
    };
  }
  return {
    label: "No email",
    tooltip: "No verified email published",
    rank: 0,
    className: "border-slate-200 bg-slate-50 text-slate-500",
  };
}

export function formatEligibility(s: string | null | undefined): string {
  if (!s) return "";
  return s.replace(/_/g, " ");
}
