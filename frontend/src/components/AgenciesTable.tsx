import * as React from "react";
import {
  useReactTable,
  getCoreRowModel,
  getSortedRowModel,
  flexRender,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowUpDown, ArrowUp, ArrowDown, Check, ExternalLink, Mail, ChevronDown, ChevronRight } from "lucide-react";
import type { AgencyRecord, BridgePlatform } from "../types";
import { agencyEmailState, isVerifiedAgencyEmail, safeUrl, cn } from "../lib/utils";
import { Button } from "./ui/button";
import { StatusDot } from "./ui/badge";
import { EmptyState } from "./ui/empty-state";
import { Tooltip } from "./ui/tooltip";

interface AgenciesTableProps {
  rows: AgencyRecord[];
  bridges: BridgePlatform[];
  bridgeDone: Record<string, boolean>;
  onToggleBridge: (name: string, checked: boolean) => void;
  onSelect: (agency: AgencyRecord) => void;
  onMarkPitched: (agency: AgencyRecord) => void;
  onClearFilters: () => void;
  busyIds: Set<number>;
}

export function AgenciesTable({
  rows,
  bridges,
  bridgeDone,
  onToggleBridge,
  onSelect,
  onMarkPitched,
  onClearFilters,
  busyIds,
}: AgenciesTableProps) {
  const [sorting, setSorting] = React.useState<SortingState>([]);
  const [bridgesOpen, setBridgesOpen] = React.useState(false);

  const columns = React.useMemo<ColumnDef<AgencyRecord>[]>(
    () => [
      {
        id: "name",
        accessorFn: (a) => a.name,
        header: "Studio",
        cell: ({ row }) => {
          const a = row.original;
          const hasEmail = isVerifiedAgencyEmail(a);
          const tone =
            a.status === "replied" || a.status === "interview"
              ? "ok"
              : a.status === "pitched"
              ? "accent"
              : hasEmail
              ? "ok"
              : "neutral";
          const tip =
            a.status === "replied"
              ? "Replied"
              : a.status === "pitched"
              ? "Pitched"
              : hasEmail
              ? "Verified email"
              : "No email published";
          return (
            <div className="min-w-0 flex items-center gap-2.5">
              <Tooltip content={tip} side="right">
                <span className="inline-flex p-0.5 shrink-0">
                  <StatusDot tone={tone} />
                </span>
              </Tooltip>
              <button
                type="button"
                onClick={() => onSelect(a)}
                className="text-left text-[13.5px] font-medium text-slate-900 hover:text-[#0f766e] truncate cursor-pointer focus-visible:underline"
              >
                {a.name}
              </button>
            </div>
          );
        },
      },
      {
        id: "location",
        accessorFn: (a) => `${a.country} ${a.city}`,
        header: "Location",
        cell: ({ row }) => {
          const a = row.original;
          const loc = [a.city, a.country].filter(Boolean).join(", ");
          return (
            <div className="min-w-0">
              <div className="text-[13px] text-slate-800 truncate">{loc || "—"}</div>
              {a.primary_email && (
                <div className="text-[12px] text-slate-500 font-mono truncate">{a.primary_email}</div>
              )}
            </div>
          );
        },
      },
      {
        id: "email",
        accessorFn: (a) => agencyEmailState(a).rank,
        header: "Email",
        cell: ({ row }) => {
          const es = agencyEmailState(row.original);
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
        id: "currency",
        accessorFn: (a) => a.region_currency,
        header: "Market",
        cell: ({ row }) => (
          <span className="font-mono text-[12px] text-slate-600 whitespace-nowrap">
            {row.original.region_currency || "—"}
          </span>
        ),
      },
      {
        id: "action",
        enableSorting: false,
        header: () => <span className="sr-only">Action</span>,
        cell: ({ row }) => {
          const a = row.original;
          const siteUrl = safeUrl(a.careers_url || a.website);
          const isBusy = busyIds.has(a.id);

          if (a.status === "pitched" || a.status === "replied" || a.status === "interview") {
            return (
              <div className="flex items-center justify-end gap-1.5" onClick={(e) => e.stopPropagation()}>
                <span className="inline-flex items-center gap-1 text-[12px] font-medium text-emerald-700 whitespace-nowrap">
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  {a.status === "replied" ? "Replied" : "Pitched"}
                </span>
                {siteUrl && (
                  <Tooltip content="Open website">
                    <Button variant="ghost" size="icon" asChild className="h-7 w-7">
                      <a href={siteUrl} target="_blank" rel="noopener noreferrer" aria-label="Open website">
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
              {(a.gmail_draft_id || a.gmail_draft_url) && (
                <Tooltip content={`Open Gmail draft (${a.primary_email || "verified"})`}>
                  <Button variant="secondary" size="sm" asChild className="h-7 px-2 text-[12px] border-teal-200 text-[#0f766e] hover:bg-teal-50">
                    <a
                      href={safeUrl(a.gmail_draft_url) || "https://mail.google.com/mail/u/0/#drafts"}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      <Mail className="h-3 w-3" aria-hidden="true" />
                      Draft
                    </a>
                  </Button>
                </Tooltip>
              )}
              {siteUrl && (
                <Tooltip content="Open website / careers">
                  <Button variant="ghost" size="icon" asChild className="h-7 w-7">
                    <a href={siteUrl} target="_blank" rel="noopener noreferrer" aria-label="Open website">
                      <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  </Button>
                </Tooltip>
              )}
              <Button
                variant="primary"
                size="sm"
                loading={isBusy}
                onClick={() => onMarkPitched(a)}
                className="h-7 px-2.5 text-[12px]"
              >
                Pitched
              </Button>
            </div>
          );
        },
      },
    ],
    [busyIds, onSelect, onMarkPitched]
  );

  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });

  const doneCount = bridges.filter((b) => bridgeDone[b.name]).length;

  return (
    <div>
      {bridges.length > 0 && (
        <div className="border-b border-slate-200 bg-slate-50/40">
          <button
            type="button"
            onClick={() => setBridgesOpen((v) => !v)}
            className="flex w-full items-center justify-between px-4 py-2.5 text-left text-[12.5px] font-medium text-slate-700 hover:bg-slate-50 cursor-pointer transition-colors"
          >
            <span className="inline-flex items-center gap-1.5">
              {bridgesOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
              Bridge platforms checklist
              <span className="font-mono text-[11.5px] text-slate-500 ml-1 tabular-nums">
                {doneCount}/{bridges.length}
              </span>
            </span>
            <span className="text-[12px] text-slate-500">{bridgesOpen ? "Hide" : "Show"}</span>
          </button>
          {bridgesOpen && (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-px bg-slate-200 border-t border-slate-200">
              {bridges.map((b) => {
                const checked = Boolean(bridgeDone[b.name]);
                const u = safeUrl(b.url);
                return (
                  <div key={b.name} className="bg-white p-3 flex flex-col gap-1">
                    <label className="flex items-center gap-2 text-[13px] font-medium text-slate-900 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={(e) => onToggleBridge(b.name, e.target.checked)}
                        className="h-3.5 w-3.5 rounded border-slate-300 text-[#0f766e] accent-[#0f766e]"
                      />
                      <span className="truncate">{b.name}</span>
                    </label>
                    <div className="text-[11.5px] text-slate-500 pl-5">
                      {b.region} · {b.model}
                    </div>
                    {u && (
                      <a
                        href={u}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="pl-5 mt-0.5 text-[12px] font-medium text-[#0f766e] hover:underline inline-flex items-center gap-1 w-fit"
                      >
                        Open portal
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {!rows.length ? (
        <EmptyState
          title="No matching agencies"
          description="Clear your filters or search term to view other studios."
          actionLabel="Clear filters"
          onAction={onClearFilters}
        />
      ) : (
        <div className="w-full overflow-x-auto">
          <table className="w-full min-w-[820px] table-fixed border-collapse text-left">
            <thead>
              {table.getHeaderGroups().map((hg) => (
                <tr key={hg.id} className="border-b border-slate-200 bg-slate-50/70">
                  {hg.headers.map((header) => {
                    const canSort = header.column.getCanSort();
                    const sorted = header.column.getIsSorted();
                    const align =
                      header.id === "currency" || header.id === "action"
                        ? "text-right"
                        : header.id === "email"
                        ? "text-center"
                        : "text-left";
                    const width =
                      header.id === "name"
                        ? ""
                        : header.id === "location"
                        ? "w-[235px]"
                        : header.id === "email"
                        ? "w-[100px]"
                        : header.id === "currency"
                        ? "w-[115px]"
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
                              "inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer",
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
                const a = row.original;
                return (
                  <tr
                    key={row.id}
                    onClick={() => onSelect(a)}
                    className="group cursor-pointer hover:bg-slate-50/80 transition-colors"
                  >
                    {row.getVisibleCells().map((cell) => {
                      const align =
                        cell.column.id === "currency" || cell.column.id === "action"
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
                            cell.column.id === "name" || cell.column.id === "location"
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
      )}
    </div>
  );
}
