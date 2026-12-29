import * as React from "react";
import {
  useReactTable,
  getCoreRowModel,
  getSortedRowModel,
  flexRender,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowUpDown, ArrowUp, ArrowDown, Check, ExternalLink, Mail, X } from "lucide-react";
import type { JobRecord } from "../types";
import {
  contactStatus,
  formatShortDate,
  isVerifiedEmail,
  jobEmailState,
  safeUrl,
  scoreOf,
  cn,
} from "../lib/utils";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/badge";
import { EmptyState } from "./ui/empty-state";
import { Tooltip } from "./ui/tooltip";

interface JobsTableProps {
  rows: JobRecord[];
  view: "intl" | "india" | "followup" | "applied";
  onSelect: (job: JobRecord) => void;
  onMarkApplied: (job: JobRecord) => void;
  onReject: (job: JobRecord) => void;
  onClearFilters: () => void;
  busyIds: Set<number>;
}

export function JobsTable({
  rows,
  view,
  onSelect,
  onMarkApplied,
  onReject,
  onClearFilters,
  busyIds,
}: JobsTableProps) {
  const [sorting, setSorting] = React.useState<SortingState>(
    view === "followup"
      ? [{ id: "date", desc: false }]
      : [{ id: "score", desc: true }]
  );

  React.useEffect(() => {
    setSorting(
      view === "followup"
        ? [{ id: "date", desc: false }]
        : [{ id: "score", desc: true }]
    );
  }, [view]);

  const columns = React.useMemo<ColumnDef<JobRecord>[]>(
    () => [
      {
        id: "role",
        accessorFn: (j) => j.title,
        header: "Role",
        cell: ({ row }) => {
          const j = row.original;
          const cs = contactStatus(j);
          const dotTone =
            cs.tone === "ok"
              ? "ok"
              : cs.tone === "draft"
              ? "accent"
              : cs.tone === "bad"
              ? "bad"
              : cs.tone === "warn"
              ? "warn"
              : "neutral";
          return (
            <div className="min-w-0 flex items-center gap-2.5">
              <Tooltip content={cs.label} side="right">
                <span className="inline-flex p-0.5 shrink-0">
                  <StatusDot tone={dotTone} />
                </span>
              </Tooltip>
              <button
                type="button"
                onClick={() => onSelect(j)}
                className="text-left text-[13.5px] font-medium text-slate-900 hover:text-[#0f766e] truncate cursor-pointer focus-visible:underline"
              >
                {j.title}
              </button>
            </div>
          );
        },
      },
      {
        id: "company",
        accessorFn: (j) => j.company,
        header: "Company",
        cell: ({ row }) => {
          const j = row.original;
          const loc = j.location || (j.is_remote ? "Remote" : j.country || "");
          const hasVerEmail = isVerifiedEmail(j) && j.primary_email;
          return (
            <div className="min-w-0">
              <div className="text-[13px] text-slate-800 truncate">{j.company}</div>
              {loc && <div className="text-[12px] text-slate-500 truncate">{loc}</div>}
              {hasVerEmail && (
                <div className="text-[11px] font-mono text-[#0f766e] truncate">{j.primary_email}</div>
              )}
            </div>
          );
        },
      },
      {
        id: "email",
        accessorFn: (j) => jobEmailState(j).rank,
        header: "Email",
        cell: ({ row }) => {
          const es = jobEmailState(row.original);
          return (
            <Tooltip content={es.tooltip} side="top">
              <span
                className={cn(
                  "inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-medium leading-none whitespace-nowrap",
                  es.className
                )}
              >
                {es.label}
              </span>
            </Tooltip>
          );
        },
      },
      {
        id: "score",
        accessorFn: (j) => scoreOf(j),
        header: "Score",
        cell: ({ row }) => {
          const sc = scoreOf(row.original);
          return (
            <span
              className={cn(
                "font-mono text-[12.5px] tabular-nums",
                sc >= 82
                  ? "text-[#0f766e] font-semibold"
                  : sc >= 65
                  ? "text-slate-700 font-medium"
                  : "text-slate-500"
              )}
            >
              {sc}
            </span>
          );
        },
      },
      {
        id: "date",
        accessorFn: (j) =>
          view === "followup"
            ? j.followup_at || "9999"
            : view === "applied"
            ? j.email_sent_at || j.applied_at || j.date_posted || ""
            : j.date_posted || "",
        header: view === "followup" ? "Due" : view === "applied" ? "Sent" : "Posted",
        cell: ({ row }) => {
          const j = row.original;
          const val =
            view === "followup"
              ? j.followup_at
              : view === "applied"
              ? j.email_sent_at || j.applied_at || j.date_posted
              : j.date_posted;
          return (
            <span className="font-mono text-[12px] text-slate-500 tabular-nums whitespace-nowrap">
              {formatShortDate(val)}
            </span>
          );
        },
      },
      {
        id: "action",
        enableSorting: false,
        header: () => <span className="sr-only">Action</span>,
        cell: ({ row }) => {
          const j = row.original;
          const applyUrl = safeUrl(j.job_url_direct) || safeUrl(j.job_url);
          const hasDraft = Boolean(j.gmail_draft_id || j.gmail_draft_url);
          const draftHref =
            safeUrl(j.gmail_draft_url) ||
            (j.gmail_draft_id ? "https://mail.google.com/mail/u/0/#drafts" : "");
          const isBusy = busyIds.has(j.id);

          if (j.status === "applied") {
            return (
              <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
                <span className="inline-flex items-center gap-1 text-[12px] font-medium text-emerald-700 whitespace-nowrap">
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  {j.outcome === "bounced" ? "Bounced" : j.email_sent ? "Sent" : "Applied"}
                </span>
                {applyUrl && (
                  <Tooltip content="Open listing">
                    <Button variant="ghost" size="icon" asChild className="h-7 w-7">
                      <a href={applyUrl} target="_blank" rel="noopener noreferrer" aria-label="Open listing">
                        <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    </Button>
                  </Tooltip>
                )}
              </div>
            );
          }

          return (
            <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
              {hasDraft && draftHref && (
                <Tooltip content={`Open Gmail draft (${j.primary_email || "verified"})`}>
                  <Button variant="secondary" size="sm" asChild className="h-7 px-2 text-[12px] border-teal-200 text-[#0f766e] hover:bg-teal-50">
                    <a href={draftHref} target="_blank" rel="noopener noreferrer">
                      <Mail className="h-3 w-3" aria-hidden="true" />
                      Draft
                    </a>
                  </Button>
                </Tooltip>
              )}
              {applyUrl && (
                <Button variant="primary" size="sm" asChild className="h-7 px-2.5 text-[12px]">
                  <a href={applyUrl} target="_blank" rel="noopener noreferrer">
                    Apply
                  </a>
                </Button>
              )}
              <Tooltip content="Mark applied">
                <Button
                  variant="secondary"
                  size="icon"
                  disabled={isBusy}
                  onClick={() => onMarkApplied(j)}
                  aria-label="Mark applied"
                  className="h-7 w-7 text-emerald-700 hover:bg-emerald-50 hover:border-emerald-200"
                >
                  <Check className="h-3.5 w-3.5" />
                </Button>
              </Tooltip>
              <Tooltip content="Skip / Reject">
                <Button
                  variant="ghost"
                  size="icon"
                  disabled={isBusy}
                  onClick={() => onReject(j)}
                  aria-label="Reject job"
                  className="h-7 w-7 text-slate-400 hover:text-red-600 hover:bg-red-50"
                >
                  <X className="h-3.5 w-3.5" />
                </Button>
              </Tooltip>
            </div>
          );
        },
      },
    ],
    [view, busyIds, onSelect, onMarkApplied, onReject]
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  if (!rows.length) {
    return (
      <EmptyState
        title="No matching jobs"
        description="Adjust your search query or filters to see other roles in this queue."
        actionLabel="Clear filters"
        onAction={onClearFilters}
      />
    );
  }

  return (
    <div className="w-full overflow-x-auto">
      <table className="w-full min-w-[850px] table-fixed border-collapse text-left">
        <thead>
          {table.getHeaderGroups().map((hg) => (
            <tr key={hg.id} className="border-b border-slate-200 bg-slate-50/70">
              {hg.headers.map((header) => {
                const canSort = header.column.getCanSort();
                const sorted = header.column.getIsSorted();
                const align =
                  header.id === "score" || header.id === "date" || header.id === "action"
                    ? "text-right"
                    : header.id === "email"
                    ? "text-center"
                    : "text-left";
                const width =
                  header.id === "role"
                    ? ""
                    : header.id === "company"
                    ? "w-[195px]"
                    : header.id === "email"
                    ? "w-[96px]"
                    : header.id === "score"
                    ? "w-[64px]"
                    : header.id === "date"
                    ? "w-[82px]"
                    : "w-[210px]";
                return (
                  <th
                    key={header.id}
                    scope="col"
                    className={cn(
                      "px-3 py-2.5 text-[11.5px] font-medium text-slate-500 select-none whitespace-nowrap",
                      align,
                      width
                    )}
                  >
                    {canSort ? (
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className={cn(
                          "inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer transition-colors",
                          align === "text-right" && "ml-auto",
                          align === "text-center" && "mx-auto"
                        )}
                      >
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        {sorted === "asc" ? (
                          <ArrowUp className="h-3 w-3 text-slate-700" />
                        ) : sorted === "desc" ? (
                          <ArrowDown className="h-3 w-3 text-slate-700" />
                        ) : (
                          <ArrowUpDown className="h-3 w-3 text-slate-300" />
                        )}
                      </button>
                    ) : (
                      flexRender(header.column.columnDef.header, header.getContext())
                    )}
                  </th>
                );
              })}
            </tr>
          ))}
        </thead>
        <tbody className="divide-y divide-slate-100">
          {table.getRowModel().rows.map((row) => {
            const j = row.original;
            return (
              <tr
                key={row.id}
                onClick={() => onSelect(j)}
                className="group cursor-pointer hover:bg-slate-50/80 transition-colors"
              >
                {row.getVisibleCells().map((cell) => {
                  const align =
                    cell.column.id === "score" ||
                    cell.column.id === "date" ||
                    cell.column.id === "action"
                      ? "text-right"
                      : cell.column.id === "email"
                      ? "text-center"
                      : "text-left";
                  return (
                    <td
                      key={cell.id}
                      className={cn(
                        "px-3 py-3 align-middle",
                        align,
                        cell.column.id === "role" || cell.column.id === "company"
                          ? "max-w-0"
                          : "whitespace-nowrap"
                      )}
                    >
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  );
                })}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
