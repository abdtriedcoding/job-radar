import * as React from "react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { AnimatePresence, motion } from "framer-motion";
import {
  Globe,
  Building2,
  MapPin,
  Clock,
  CheckCircle2,
  History,
  BookOpen,
  Search,
  SlidersHorizontal,
  RefreshCw,
  Download,
  Menu,
  X,
  AlertCircle,
  Radar,
} from "lucide-react";
import type { AgencyRecord, DashboardState, JobRecord, NavView } from "./types";
import {
  agencyEmailState,
  cn,
  isFollowupDue,
  isVerifiedAgencyEmail,
  isVerifiedEmail,
  jobEmailState,
  plusDays,
  todayIso,
} from "./lib/utils";
import { Button } from "./components/ui/button";
import { TooltipProvider } from "./components/ui/tooltip";
import { TableSkeleton } from "./components/ui/empty-state";
import { JobsTable } from "./components/JobsTable";
import { AgenciesTable } from "./components/AgenciesTable";
import { JobDetailDrawer, AgencyDetailDrawer } from "./components/DetailDrawer";
import { RunsView } from "./components/RunsView";
import { AnswersView } from "./components/AnswersView";

declare global {
  interface Window {
    __JR_IS_STATIC__?: boolean;
    __JR_INITIAL_STATE__?: DashboardState;
  }
}

const OVERLAY_KEY = "job_radar_v2_overlay";
const BRIDGE_KEY = "job_radar_v2_bridges";

function loadInitialState(): { state: DashboardState; isStatic: boolean } {
  const isStatic = Boolean(window.__JR_IS_STATIC__);
  const raw = window.__JR_INITIAL_STATE__ || {
    runs: [],
    daily_summary: [],
    jobs: [],
    agencies: [],
    bridges: [],
    answers_bank: [],
  };
  const state: DashboardState = JSON.parse(JSON.stringify(raw));
  if (isStatic) {
    try {
      const ov = JSON.parse(localStorage.getItem(OVERLAY_KEY) || "{}");
      if (ov.jobs) {
        for (const j of state.jobs) {
          if (ov.jobs[j.id]) Object.assign(j, ov.jobs[j.id]);
        }
      }
      if (ov.agencies) {
        for (const a of state.agencies) {
          if (ov.agencies[a.id]) Object.assign(a, ov.agencies[a.id]);
        }
      }
    } catch {
      // ignore invalid localStorage
    }
  }
  return { state, isStatic };
}

function saveLocalOverlay(kind: "jobs" | "agencies", id: number, patch: Record<string, unknown>) {
  try {
    const ov = JSON.parse(localStorage.getItem(OVERLAY_KEY) || '{"jobs":{},"agencies":{}}');
    ov[kind] = ov[kind] || {};
    ov[kind][id] = Object.assign(ov[kind][id] || {}, patch);
    localStorage.setItem(OVERLAY_KEY, JSON.stringify(ov));
  } catch {
    // ignore storage quota errors
  }
}

type FilterKey =
  | "all"
  | "verified"
  | "email_sent"
  | "email_draft"
  | "email_not_sent"
  | "email_none"
  | "email_bounced"
  | "worldwide"
  | "relocation"
  | "startup"
  | "agency"
  | "ats"
  | "pitched";

function jobLocationBuckets(j: JobRecord): string[] {
  const loc = (j.location || "").toLowerCase();
  const buckets: string[] = [];
  if (loc.includes("gurugram") || loc.includes("gurgaon") || /^hr,\s*india/.test(loc)) {
    buckets.push("Gurugram / Gurgaon");
  }
  if (loc.includes("noida") || loc.includes("greater noida") || /^up,\s*india/.test(loc)) {
    buckets.push("Noida");
  }
  if (loc.includes("delhi") || loc.includes("ncr") || /^dl,\s*india/.test(loc) || loc.includes("faridabad")) {
    buckets.push("Delhi / NCR");
  }
  if (loc.includes("bengaluru") || loc.includes("bangalore") || /^ka,\s*india/.test(loc)) {
    buckets.push("Bengaluru");
  }
  if (loc.includes("hyderabad") || loc.includes("secunderabad") || /^ts,\s*india/.test(loc)) {
    buckets.push("Hyderabad");
  }
  if (loc.includes("pune") || /^mh,\s*india/.test(loc)) {
    buckets.push("Pune");
  }
  if (loc.includes("chennai") || /^tn,\s*india/.test(loc)) {
    buckets.push("Chennai");
  }
  if (j.work_eligibility === "india_remote" || (j.is_remote && loc.includes("india"))) {
    buckets.push("Remote (India)");
  }
  if (j.work_eligibility === "worldwide_remote" || loc.includes("worldwide") || loc.includes("anywhere") || loc.includes("global")) {
    buckets.push("Worldwide Remote");
  }
  if (loc.includes("singapore")) buckets.push("Singapore");
  if (loc.includes("london") || loc.includes("united kingdom") || /\buk\b/.test(loc)) buckets.push("UK");
  if (/\b(germany|berlin|munich|netherlands|amsterdam|poland|warsaw|ireland|dublin|france|paris|sweden|norway|denmark|spain|portugal|estonia|switzerland|europe|emea|romania|czech|prague)\b/.test(loc)) {
    buckets.push("Europe");
  }
  if (/\b(usa|united states|u\.s\.|canada|toronto|vancouver|san francisco|new york|austin|seattle|boston|remote,\s*us)\b/.test(loc)) {
    buckets.push("US / Canada");
  }
  if (buckets.length === 0) buckets.push(j.is_remote ? "Remote (Other)" : "Other");
  return buckets;
}

function agencyLocationBucket(a: AgencyRecord): string {
  const txt = `${a.country || ""} ${a.city || ""}`.toLowerCase();
  if (txt.includes("worldwide") || txt.includes("global")) return "Worldwide Remote";
  if (txt.includes("india") || txt.includes("bengaluru") || txt.includes("gurugram") || txt.includes("gurgaon") || txt.includes("pune") || txt.includes("noida") || txt.includes("hyderabad")) return "India";
  if (txt.includes("uk") || txt.includes("united kingdom") || txt.includes("london")) return "UK";
  if (txt.includes("us") || txt.includes("americas") || txt.includes("canada")) return "US / Canada";
  if (txt.includes("europe") || txt.includes("poland") || txt.includes("germany") || txt.includes("netherlands") || txt.includes("estonia") || txt.includes("czech") || txt.includes("sweden") || txt.includes("france")) return "Europe";
  if (txt.includes("singapore") || txt.includes("asia")) return "APAC / Singapore";
  if (txt.includes("australia") || txt.includes("new zealand")) return "Australia / NZ";
  if (txt.includes("uae") || txt.includes("dubai")) return "UAE";
  return a.country || "Other";
}

export default function App() {
  const initial = React.useMemo(() => loadInitialState(), []);
  const [state, setState] = React.useState<DashboardState>(initial.state);
  const isStatic = initial.isStatic;

  const [activeView, setActiveView] = React.useState<NavView>("intl");
  const [search, setSearch] = React.useState("");
  const [filterKey, setFilterKey] = React.useState<FilterKey>("all");
  const [locationFilter, setLocationFilter] = React.useState<string>("all");
  const [showMnc, setShowMnc] = React.useState(false);

  const [selectedJobId, setSelectedJobId] = React.useState<number | null>(null);
  const [selectedAgencyId, setSelectedAgencyId] = React.useState<number | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = React.useState(false);

  const [refreshing, setRefreshing] = React.useState(false);
  const [errorBanner, setErrorBanner] = React.useState<string | null>(null);
  const [busyJobIds, setBusyJobIds] = React.useState<Set<number>>(new Set());
  const [busyAgencyIds, setBusyAgencyIds] = React.useState<Set<number>>(new Set());
  const [toast, setToast] = React.useState<{ msg: string; tone?: "default" | "error" } | null>(null);

  const [bridgeDone, setBridgeDone] = React.useState<Record<string, boolean>>(() => {
    try {
      return JSON.parse(localStorage.getItem(BRIDGE_KEY) || "{}");
    } catch {
      return {};
    }
  });

  const searchRef = React.useRef<HTMLInputElement>(null);
  const toastTimer = React.useRef<number | null>(null);

  const showToast = React.useCallback((msg: string, tone: "default" | "error" = "default") => {
    setToast({ msg, tone });
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(null), 2400);
  }, []);

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (
        e.key === "/" &&
        document.activeElement?.tagName !== "INPUT" &&
        document.activeElement?.tagName !== "TEXTAREA" &&
        document.activeElement?.tagName !== "SELECT"
      ) {
        e.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const visibleJobs = React.useMemo(
    () => state.jobs.filter((j) => showMnc || j.company_type !== "mnc"),
    [state.jobs, showMnc]
  );

  const counts = React.useMemo(() => {
    const intlActiveRows = visibleJobs.filter(
      (j) =>
        (j.status === "shortlisted" || j.status === "watch") &&
        (j.market === "intl_remote" || j.market === "agency")
    );
    const indiaActiveRows = visibleJobs.filter(
      (j) => (j.status === "shortlisted" || j.status === "watch") && j.market === "india_backup"
    );
    const intl = intlActiveRows.length;
    const india = indiaActiveRows.length;
    const intlWithEmail = intlActiveRows.filter(
      (j) => isVerifiedEmail(j) || j.email_sent || Boolean(j.gmail_draft_id || j.gmail_draft_url)
    ).length;
    const indiaWithEmail = indiaActiveRows.filter(
      (j) => isVerifiedEmail(j) || j.email_sent || Boolean(j.gmail_draft_id || j.gmail_draft_url)
    ).length;
    const intlEmailPct = intl ? Math.round((intlWithEmail * 100) / intl) : 0;
    const indiaEmailPct = india ? Math.round((indiaWithEmail * 100) / india) : 0;
    const agenciesToPitchRows = state.agencies.filter((a) => a.status === "to_pitch");
    const agenciesWithEmail = agenciesToPitchRows.filter((a) => isVerifiedAgencyEmail(a)).length;
    const agenciesEmailPct = agenciesToPitchRows.length
      ? Math.round((agenciesWithEmail * 100) / agenciesToPitchRows.length)
      : 0;
    const intlAllActive = state.jobs.filter(
      (j) =>
        (j.status === "shortlisted" || j.status === "watch") &&
        (j.market === "intl_remote" || j.market === "agency")
    ).length;
    const indiaAllActive = state.jobs.filter(
      (j) => (j.status === "shortlisted" || j.status === "watch") && j.market === "india_backup"
    ).length;
    const intlHiddenMnc = Math.max(0, intlAllActive - intl);
    const indiaHiddenMnc = Math.max(0, indiaAllActive - india);
    const intlApplied = state.jobs.filter(
      (j) => j.status === "applied" && (j.market === "intl_remote" || j.market === "agency")
    ).length;
    const indiaApplied = state.jobs.filter(
      (j) => j.status === "applied" && j.market === "india_backup"
    ).length;
    const followup = visibleJobs.filter(isFollowupDue).length;
    const applied = state.jobs.filter((j) => j.status === "applied").length;
    const agencies = agenciesToPitchRows.length;
    return {
      intl,
      intlWithEmail,
      intlEmailPct,
      agencies,
      agenciesWithEmail,
      agenciesEmailPct,
      india,
      indiaWithEmail,
      indiaEmailPct,
      followup,
      applied,
      intlHiddenMnc,
      indiaHiddenMnc,
      intlApplied,
      indiaApplied,
    };
  }, [visibleJobs, state.jobs, state.agencies]);

  const baseTabJobs = React.useMemo(() => {
    const base = activeView === "applied" ? state.jobs : visibleJobs;
    return base.filter((j) => {
      if (activeView === "intl") {
        return (
          (j.status === "shortlisted" || j.status === "watch") &&
          (j.market === "intl_remote" || j.market === "agency")
        );
      }
      if (activeView === "india") {
        return (
          (j.status === "shortlisted" || j.status === "watch") &&
          j.market === "india_backup"
        );
      }
      if (activeView === "followup") return isFollowupDue(j);
      if (activeView === "applied") return j.status === "applied";
      return false;
    });
  }, [activeView, state.jobs, visibleJobs]);

  const locationOptions = React.useMemo(() => {
    const map = new Map<string, number>();
    if (activeView === "agencies") {
      const agBase = state.agencies.filter((a) =>
        filterKey === "pitched"
          ? a.status === "pitched" || a.status === "replied"
          : a.status === "to_pitch"
      );
      for (const a of agBase) {
        const b = agencyLocationBucket(a);
        map.set(b, (map.get(b) || 0) + 1);
      }
    } else {
      for (const j of baseTabJobs) {
        for (const b of jobLocationBuckets(j)) {
          map.set(b, (map.get(b) || 0) + 1);
        }
      }
    }
    return Array.from(map.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [activeView, baseTabJobs, state.agencies, filterKey]);

  const filteredJobs = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    return baseTabJobs.filter((j) => {
      if (locationFilter !== "all" && !jobLocationBuckets(j).includes(locationFilter)) {
        return false;
      }
      if (filterKey === "verified" && !isVerifiedEmail(j)) return false;
      if (filterKey === "email_sent" && jobEmailState(j).label !== "Sent") return false;
      if (filterKey === "email_draft" && jobEmailState(j).label !== "Draft") return false;
      if (filterKey === "email_not_sent" && jobEmailState(j).label !== "Not sent") return false;
      if (filterKey === "email_none" && jobEmailState(j).label !== "No email") return false;
      if (filterKey === "email_bounced" && jobEmailState(j).label !== "Bounced") return false;
      if (
        filterKey === "worldwide" &&
        !["worldwide_remote", "india_eligible_remote", "india_remote"].includes(
          j.work_eligibility
        )
      )
        return false;
      if (
        filterKey === "relocation" &&
        !["relocation_sponsored", "relocation_visa_unspecified"].includes(j.work_eligibility)
      )
        return false;
      if (filterKey === "startup" && j.company_type !== "startup") return false;
      if (filterKey === "agency" && j.company_type !== "agency") return false;
      if (q) {
        const hay = `${j.title} ${j.company} ${j.location} ${j.site} ${j.primary_email} ${j.why_fits}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [baseTabJobs, filterKey, locationFilter, search]);

  const filteredAgencies = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    return state.agencies.filter((a) => {
      if (filterKey === "pitched") {
        if (a.status !== "pitched" && a.status !== "replied") return false;
      } else {
        if (a.status !== "to_pitch") return false;
      }
      if (locationFilter !== "all" && agencyLocationBucket(a) !== locationFilter) return false;
      if (filterKey === "verified" && !isVerifiedAgencyEmail(a)) return false;
      if (filterKey === "email_sent" && agencyEmailState(a).label !== "Sent") return false;
      if (filterKey === "email_draft" && agencyEmailState(a).label !== "Draft") return false;
      if (filterKey === "email_not_sent" && agencyEmailState(a).label !== "Not sent") return false;
      if (filterKey === "email_none" && agencyEmailState(a).label !== "No email") return false;
      if (filterKey === "email_bounced" && agencyEmailState(a).label !== "Bounced") return false;
      if (filterKey === "ats" && !a.ats_slug) return false;
      if (q) {
        const hay = `${a.name} ${a.country} ${a.city} ${a.primary_email} ${(a.stack_tags || []).join(" ")} ${a.why_good_fit}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [state.agencies, filterKey, locationFilter, search]);

  const selectedJob = React.useMemo(
    () => (selectedJobId === null ? null : state.jobs.find((j) => j.id === selectedJobId) || null),
    [state.jobs, selectedJobId]
  );

  const selectedAgency = React.useMemo(
    () =>
      selectedAgencyId === null
        ? null
        : state.agencies.find((a) => a.id === selectedAgencyId) || null,
    [state.agencies, selectedAgencyId]
  );

  const patchJob = React.useCallback(
    async (id: number, patch: Partial<JobRecord>) => {
      const prev = state.jobs.find((j) => j.id === id);
      if (!prev) return;
      setBusyJobIds((s) => new Set(s).add(id));
      setState((st) => ({
        ...st,
        jobs: st.jobs.map((j) => (j.id === id ? { ...j, ...patch } : j)),
      }));

      if (isStatic) {
        saveLocalOverlay("jobs", id, patch);
        setBusyJobIds((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
        showToast("Saved locally");
        return;
      }

      try {
        const res = await fetch(`/api/jobs/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        setErrorBanner(null);
        showToast("Saved");
      } catch (err) {
        setState((st) => ({
          ...st,
          jobs: st.jobs.map((j) => (j.id === id ? prev : j)),
        }));
        const msg = err instanceof Error ? err.message : "Network error";
        setErrorBanner(`Could not save changes to job #${id}: ${msg}.`);
        showToast("Save failed", "error");
      } finally {
        setBusyJobIds((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
      }
    },
    [state.jobs, isStatic, showToast]
  );

  const patchAgency = React.useCallback(
    async (id: number, patch: Partial<AgencyRecord>) => {
      const prev = state.agencies.find((a) => a.id === id);
      if (!prev) return;
      setBusyAgencyIds((s) => new Set(s).add(id));
      setState((st) => ({
        ...st,
        agencies: st.agencies.map((a) => (a.id === id ? { ...a, ...patch } : a)),
      }));

      if (isStatic) {
        saveLocalOverlay("agencies", id, patch);
        setBusyAgencyIds((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
        showToast("Saved locally");
        return;
      }

      try {
        const res = await fetch(`/api/agencies/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        setErrorBanner(null);
        showToast("Saved");
      } catch (err) {
        setState((st) => ({
          ...st,
          agencies: st.agencies.map((a) => (a.id === id ? prev : a)),
        }));
        const msg = err instanceof Error ? err.message : "Network error";
        setErrorBanner(`Could not save changes to agency #${id}: ${msg}.`);
        showToast("Save failed", "error");
      } finally {
        setBusyAgencyIds((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
      }
    },
    [state.agencies, isStatic, showToast]
  );

  const handleRefresh = async () => {
    if (isStatic) {
      showToast("Standalone file mode — open live server to refresh");
      return;
    }
    setRefreshing(true);
    setErrorBanner(null);
    try {
      const res = await fetch("/api/state");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const next: DashboardState = await res.json();
      setState(next);
      showToast("Refreshed");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Connection failed";
      setErrorBanner(`Refresh failed: ${msg}. Verify the local server is running.`);
      showToast("Refresh failed", "error");
    } finally {
      setRefreshing(false);
    }
  };

  const handleExport = () => {
    const payload = {
      exported_at: new Date().toISOString(),
      jobs_overlay: JSON.parse(localStorage.getItem(OVERLAY_KEY) || "{}"),
      bridges: bridgeDone,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `job_radar_sync_${todayIso()}.json`;
    a.click();
    showToast("Exported sync JSON");
  };

  const handleCopy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      showToast(label);
    } catch {
      showToast("Copy failed", "error");
    }
  };

  const handleToggleBridge = (name: string, checked: boolean) => {
    const next = { ...bridgeDone, [name]: checked };
    setBridgeDone(next);
    try {
      localStorage.setItem(BRIDGE_KEY, JSON.stringify(next));
    } catch {
      // ignore
    }
    showToast(`${name}: ${checked ? "done" : "unchecked"}`);
  };

  const navItems: {
    group: string;
    items: { id: NavView; label: string; icon: React.ComponentType<{ className?: string }>; count?: number }[];
  }[] = [
    {
      group: "Queue",
      items: [
        { id: "intl", label: "Intl Remote", icon: Globe, count: counts.intl },
        { id: "agencies", label: "Pitch Agencies", icon: Building2, count: counts.agencies },
        { id: "india", label: "India Backup", icon: MapPin, count: counts.india },
        { id: "followup", label: "Follow-ups", icon: Clock, count: counts.followup },
        { id: "applied", label: "Applied", icon: CheckCircle2, count: counts.applied },
      ],
    },
    {
      group: "Workspace",
      items: [
        { id: "runs", label: "Sweep History", icon: History },
        { id: "answers", label: "Answers Bank", icon: BookOpen },
      ],
    },
  ];

  const viewMeta: Record<NavView, { title: string; subtitle: string }> = {
    intl: {
      title: "Intl Remote",
      subtitle: `${counts.intl} queued (${counts.intlWithEmail} w/ email · ${counts.intlEmailPct}%)${counts.intlHiddenMnc ? ` · ${counts.intlHiddenMnc} MNC hidden` : ""} · ${counts.intlApplied} applied.`,
    },
    agencies: {
      title: "Pitch Agencies",
      subtitle: `${counts.agencies} to pitch (${counts.agenciesWithEmail} w/ email · ${counts.agenciesEmailPct}%) · ${state.agencies.filter((a) => a.status === "pitched").length} pitched.`,
    },
    india: {
      title: "India Backup",
      subtitle: `${counts.india} queued (${counts.indiaWithEmail} w/ email · ${counts.indiaEmailPct}%)${counts.indiaHiddenMnc ? ` · ${counts.indiaHiddenMnc} MNC hidden` : ""} · ${counts.indiaApplied} applied.`,
    },
    followup: {
      title: "Follow-ups",
      subtitle: `${counts.followup} sent applications past follow-up date.`,
    },
    applied: {
      title: "Applied",
      subtitle: `${counts.applied} applications sent or submitted.`,
    },
    runs: {
      title: "Sweep History",
      subtitle: "Daily extraction totals and individual scraper runs.",
    },
    answers: {
      title: "Answers Bank",
      subtitle: "Verified single-source facts for application forms.",
    },
  };

  const activeFilters: { key: FilterKey; label: string }[] =
    activeView === "agencies"
      ? [
          { key: "all", label: "To pitch" },
          { key: "verified", label: "Verified email" },
          { key: "email_not_sent", label: "Email: Not sent" },
          { key: "email_draft", label: "Email: Draft ready" },
          { key: "email_none", label: "Email: No email" },
          { key: "ats", label: "Has public ATS" },
          { key: "pitched", label: "Already pitched" },
        ]
      : [
          { key: "all", label: "All roles" },
          { key: "verified", label: "Verified email" },
          { key: "email_sent", label: "Email: Sent" },
          { key: "email_draft", label: "Email: Draft ready" },
          { key: "email_not_sent", label: "Email: Not sent" },
          { key: "email_none", label: "Email: No email" },
          { key: "email_bounced", label: "Email: Bounced" },
          { key: "worldwide", label: "Worldwide / India-OK" },
          { key: "relocation", label: "Relocation" },
          { key: "startup", label: "Startups" },
          { key: "agency", label: "Agencies" },
        ];

  const currentFilterLabel =
    activeFilters.find((f) => f.key === filterKey)?.label || "Filter";

  const isListView =
    activeView === "intl" ||
    activeView === "india" ||
    activeView === "followup" ||
    activeView === "applied" ||
    activeView === "agencies";

  const switchView = (v: NavView) => {
    setActiveView(v);
    setFilterKey("all");
    setLocationFilter("all");
    setMobileNavOpen(false);
  };

  const latestDay = state.daily_summary[0];

  const SidebarContent = (
    <div className="flex h-full flex-col">
      <div className="flex h-14 items-center gap-2.5 border-b border-slate-200 px-4">
        <div className="flex h-7 w-7 items-center justify-center rounded-md bg-[#0f766e] text-white shrink-0">
          <Radar className="h-4 w-4" aria-hidden="true" />
        </div>
        <div className="min-w-0">
          <div className="text-[14px] font-semibold tracking-tight text-slate-900 leading-none">
            JobRadar
          </div>
          <div className="text-[11px] text-slate-500 mt-0.5 leading-none">
            {isStatic ? "Standalone snapshot" : "Local workspace"}
          </div>
        </div>
      </div>

      <nav className="flex-1 overflow-y-auto px-2.5 py-3 space-y-5" aria-label="Primary">
        {navItems.map((group) => (
          <div key={group.group} className="space-y-0.5">
            <div className="px-2.5 pb-1 text-[11px] font-medium text-slate-400">
              {group.group}
            </div>
            {group.items.map((item) => {
              const Icon = item.icon;
              const active = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => switchView(item.id)}
                  className={cn(
                    "flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-[13px] font-medium transition-colors cursor-pointer outline-none focus-visible:ring-2 focus-visible:ring-[#0f766e]/60",
                    active
                      ? "bg-slate-200/70 text-slate-900"
                      : "text-slate-600 hover:bg-slate-100 hover:text-slate-900"
                  )}
                >
                  <span className="inline-flex items-center gap-2 min-w-0">
                    <Icon
                      className={cn(
                        "h-4 w-4 shrink-0",
                        active ? "text-[#0f766e]" : "text-slate-400"
                      )}
                      aria-hidden="true"
                    />
                    <span className="truncate">{item.label}</span>
                  </span>
                  {typeof item.count === "number" && (
                    <span
                      className={cn(
                        "font-mono text-[11.5px] tabular-nums",
                        active ? "text-slate-900 font-semibold" : "text-slate-400"
                      )}
                    >
                      {item.count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        ))}
      </nav>

      {latestDay && (
        <div className="border-t border-slate-200 px-4 py-3 text-[11.5px] text-slate-500 space-y-1">
          <div className="flex items-center justify-between">
            <span>Latest sweep</span>
            <span className="font-mono text-slate-700">{latestDay.run_date}</span>
          </div>
          <div className="flex items-center justify-between">
            <span>Finalized</span>
            <span className="font-mono tabular-nums text-slate-700">
              {latestDay.finalized_total} / {latestDay.net_new} net
            </span>
          </div>
        </div>
      )}
    </div>
  );

  return (
    <TooltipProvider>
      <div className="flex h-screen w-full overflow-hidden bg-white text-slate-900">
        {/* Desktop Sidebar */}
        <aside className="hidden md:flex md:w-[232px] md:shrink-0 md:flex-col border-r border-slate-200 bg-slate-50/70">
          {SidebarContent}
        </aside>

        {/* Mobile Drawer Nav */}
        <AnimatePresence>
          {mobileNavOpen && (
            <>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.15 }}
                className="fixed inset-0 z-40 bg-slate-900/25 md:hidden"
                onClick={() => setMobileNavOpen(false)}
              />
              <motion.aside
                initial={{ x: "-100%" }}
                animate={{ x: 0 }}
                exit={{ x: "-100%" }}
                transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                className="fixed inset-y-0 left-0 z-50 w-[250px] border-r border-slate-200 bg-slate-50 md:hidden"
              >
                <div className="absolute right-2 top-3 z-10">
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label="Close navigation"
                    onClick={() => setMobileNavOpen(false)}
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>
                {SidebarContent}
              </motion.aside>
            </>
          )}
        </AnimatePresence>

        {/* Main Workspace */}
        <main className="flex flex-1 min-w-0 flex-col overflow-hidden">
          {/* Top Header */}
          <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-slate-200 px-4 md:px-5 bg-white">
            <div className="flex items-center gap-2.5 min-w-0">
              <Button
                variant="ghost"
                size="icon"
                className="md:hidden -ml-1.5"
                aria-label="Open navigation"
                onClick={() => setMobileNavOpen(true)}
              >
                <Menu className="h-4 w-4" />
              </Button>
              <div className="min-w-0">
                <h1 className="text-[16px] font-semibold tracking-tight text-slate-900 leading-tight truncate">
                  {viewMeta[activeView].title}
                </h1>
                <p className="hidden sm:block text-[12px] text-slate-500 leading-tight truncate">
                  {viewMeta[activeView].subtitle}
                </p>
              </div>
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
              <Button variant="secondary" size="sm" onClick={handleExport}>
                <Download className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Export</span>
              </Button>
              <Button
                variant="secondary"
                size="sm"
                loading={refreshing}
                onClick={handleRefresh}
              >
                {!refreshing && <RefreshCw className="h-3.5 w-3.5" />}
                <span className="hidden sm:inline">Refresh</span>
              </Button>
            </div>
          </header>

          {/* Error Banner */}
          {errorBanner && (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 border-b border-red-200 bg-red-50 px-5 py-2 text-[12.5px] text-red-800"
            >
              <span className="inline-flex items-center gap-2">
                <AlertCircle className="h-4 w-4 shrink-0" />
                {errorBanner}
              </span>
              <button
                type="button"
                onClick={() => setErrorBanner(null)}
                className="text-red-700 hover:text-red-900 cursor-pointer"
                aria-label="Dismiss error"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {/* Toolbar for list views */}
          {isListView && (
            <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 px-4 md:px-5 py-2.5 bg-white shrink-0">
              <div className="relative flex-1 min-w-[200px] max-w-md">
                <Search
                  className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400"
                  aria-hidden="true"
                />
                <input
                  ref={searchRef}
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search role, company, email… (/)"
                  className="h-8 w-full rounded-md border border-slate-200 bg-slate-50/60 pl-8 pr-3 text-[13px] text-slate-900 placeholder:text-slate-400 focus:bg-white focus:border-[#0f766e] focus:outline-none transition-colors"
                />
              </div>

              <DropdownMenu.Root>
                <DropdownMenu.Trigger asChild>
                  <Button variant="secondary" size="sm">
                    <SlidersHorizontal className="h-3.5 w-3.5 text-slate-500" />
                    <span>{currentFilterLabel}</span>
                  </Button>
                </DropdownMenu.Trigger>
                <DropdownMenu.Portal>
                  <DropdownMenu.Content
                    align="start"
                    sideOffset={6}
                    className="z-50 min-w-[190px] rounded-md border border-slate-200 bg-white p-1 shadow-sm"
                  >
                    {activeFilters.map((f) => (
                      <DropdownMenu.Item
                        key={f.key}
                        onSelect={() => setFilterKey(f.key)}
                        className={cn(
                          "flex items-center justify-between rounded px-2.5 py-1.5 text-[12.5px] cursor-pointer outline-none",
                          filterKey === f.key
                            ? "bg-teal-50 text-[#0f766e] font-medium"
                            : "text-slate-700 hover:bg-slate-100"
                        )}
                      >
                        <span>{f.label}</span>
                        {filterKey === f.key && <span className="h-1.5 w-1.5 rounded-full bg-[#0f766e]" />}
                      </DropdownMenu.Item>
                    ))}
                    {activeView !== "agencies" && (
                      <>
                        <DropdownMenu.Separator className="my-1 h-px bg-slate-100" />
                        <DropdownMenu.Item
                          onSelect={() => setShowMnc((v) => !v)}
                          className="flex items-center justify-between rounded px-2.5 py-1.5 text-[12.5px] text-slate-700 hover:bg-slate-100 cursor-pointer outline-none"
                        >
                          <span>Show MNCs</span>
                          <span className="font-mono text-[11px] text-slate-500">
                            {showMnc ? "ON" : "OFF"}
                          </span>
                        </DropdownMenu.Item>
                      </>
                    )}
                  </DropdownMenu.Content>
                </DropdownMenu.Portal>
              </DropdownMenu.Root>

              <DropdownMenu.Root>
                <DropdownMenu.Trigger asChild>
                  <Button variant="secondary" size="sm">
                    <MapPin className="h-3.5 w-3.5 text-slate-500" />
                    <span>{locationFilter === "all" ? "All locations" : locationFilter}</span>
                  </Button>
                </DropdownMenu.Trigger>
                <DropdownMenu.Portal>
                  <DropdownMenu.Content
                    align="start"
                    sideOffset={6}
                    className="z-50 max-h-[320px] min-w-[215px] overflow-y-auto rounded-md border border-slate-200 bg-white p-1 shadow-sm"
                  >
                    <DropdownMenu.Item
                      onSelect={() => setLocationFilter("all")}
                      className={cn(
                        "flex items-center justify-between rounded px-2.5 py-1.5 text-[12.5px] cursor-pointer outline-none",
                        locationFilter === "all"
                          ? "bg-teal-50 text-[#0f766e] font-medium"
                          : "text-slate-700 hover:bg-slate-100"
                      )}
                    >
                      <span>All locations</span>
                      {locationFilter === "all" && <span className="h-1.5 w-1.5 rounded-full bg-[#0f766e]" />}
                    </DropdownMenu.Item>
                    <DropdownMenu.Separator className="my-1 h-px bg-slate-100" />
                    {locationOptions.map(([locLabel, count]) => (
                      <DropdownMenu.Item
                        key={locLabel}
                        onSelect={() => setLocationFilter(locLabel)}
                        className={cn(
                          "flex items-center justify-between gap-3 rounded px-2.5 py-1.5 text-[12.5px] cursor-pointer outline-none",
                          locationFilter === locLabel
                            ? "bg-teal-50 text-[#0f766e] font-medium"
                            : "text-slate-700 hover:bg-slate-100"
                        )}
                      >
                        <span className="truncate">{locLabel}</span>
                        <span className="font-mono text-[11px] tabular-nums text-slate-400">
                          {count}
                        </span>
                      </DropdownMenu.Item>
                    ))}
                  </DropdownMenu.Content>
                </DropdownMenu.Portal>
              </DropdownMenu.Root>

              {(search || filterKey !== "all" || locationFilter !== "all" || showMnc) && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setSearch("");
                    setFilterKey("all");
                    setLocationFilter("all");
                    setShowMnc(false);
                  }}
                >
                  Reset
                </Button>
              )}

              <div className="ml-auto hidden sm:block font-mono text-[12px] text-slate-500 tabular-nums">
                {activeView === "agencies" ? filteredAgencies.length : filteredJobs.length} rows
              </div>
            </div>
          )}

          {/* Content Scroll Area */}
          <div className="flex-1 overflow-y-auto bg-white">
            {refreshing ? (
              <TableSkeleton rows={10} />
            ) : activeView === "agencies" ? (
              <AgenciesTable
                rows={filteredAgencies}
                bridges={state.bridges}
                bridgeDone={bridgeDone}
                onToggleBridge={handleToggleBridge}
                onSelect={(a) => setSelectedAgencyId(a.id)}
                onMarkPitched={(a) =>
                  patchAgency(a.id, { status: "pitched", followup_at: plusDays(5) })
                }
                onClearFilters={() => {
                  setSearch("");
                  setFilterKey("all");
                  setLocationFilter("all");
                }}
                busyIds={busyAgencyIds}
              />
            ) : activeView === "runs" ? (
              <RunsView dailySummary={state.daily_summary} runs={state.runs} />
            ) : activeView === "answers" ? (
              <AnswersView answers={state.answers_bank} onCopy={handleCopy} />
            ) : (
              <JobsTable
                rows={filteredJobs}
                view={activeView}
                onSelect={(j) => setSelectedJobId(j.id)}
                onMarkApplied={(j) => patchJob(j.id, { status: "applied" })}
                onReject={(j) => patchJob(j.id, { status: "rejected" })}
                onClearFilters={() => {
                  setSearch("");
                  setFilterKey("all");
                  setLocationFilter("all");
                  setShowMnc(false);
                }}
                busyIds={busyJobIds}
              />
            )}
          </div>
        </main>

        {/* Drawers */}
        <JobDetailDrawer
          job={selectedJob}
          candidate={state.candidate}
          open={selectedJob !== null}
          onOpenChange={(open) => {
            if (!open) setSelectedJobId(null);
          }}
          onPatch={patchJob}
          onCopy={handleCopy}
          busy={selectedJob !== null && busyJobIds.has(selectedJob.id)}
        />
        <AgencyDetailDrawer
          agency={selectedAgency}
          open={selectedAgency !== null}
          onOpenChange={(open) => {
            if (!open) setSelectedAgencyId(null);
          }}
          onPatch={patchAgency}
          onCopy={handleCopy}
          busy={selectedAgency !== null && busyAgencyIds.has(selectedAgency.id)}
        />

        {/* Toast */}
        <AnimatePresence>
          {toast && (
            <motion.div
              role="status"
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 8 }}
              transition={{ duration: 0.16 }}
              className={cn(
                "fixed bottom-5 right-5 z-[60] rounded-md px-3.5 py-2 text-[12.5px] font-medium text-white shadow-sm",
                toast.tone === "error" ? "bg-[#b91c1c]" : "bg-slate-900"
              )}
            >
              {toast.msg}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </TooltipProvider>
  );
}
