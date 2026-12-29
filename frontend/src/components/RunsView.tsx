import type { DailySummary, SweepRun } from "../types";
import { EmptyState } from "./ui/empty-state";

export function RunsView({
  dailySummary,
  runs,
}: {
  dailySummary: DailySummary[];
  runs: SweepRun[];
}) {
  if (!dailySummary.length && !runs.length) {
    return (
      <EmptyState
        title="No sweeps recorded yet"
        description="Run the JobRadar pipeline to populate daily totals and source sweep logs."
      />
    );
  }

  return (
    <div className="space-y-8 p-5">
      <section className="space-y-2.5">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">Daily summary</h2>
          <p className="text-[12.5px] text-slate-500">
            Combined sweep totals per day, excluding legacy tracker imports.
          </p>
        </div>
        <div className="overflow-x-auto rounded-md border border-slate-200">
          <table className="w-full border-collapse text-left text-[12.5px]">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-[11px] font-medium text-slate-500">
                <th className="px-2.5 py-2">Date</th>
                <th className="px-2.5 py-2 text-right">Sweeps</th>
                <th className="px-2.5 py-2 text-right">Scanned</th>
                <th className="px-2.5 py-2 text-right">Net-new</th>
                <th className="px-2.5 py-2 text-right">Finalized</th>
                <th className="px-2.5 py-2 text-right">Apply</th>
                <th className="px-2.5 py-2 text-right">Watch</th>
                <th className="px-2.5 py-2 text-right">Discarded</th>
                <th className="px-2.5 py-2 text-right">Pending</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {dailySummary.map((d) => (
                <tr key={d.run_date} className="hover:bg-slate-50/70">
                  <td className="px-2.5 py-2.5 font-mono text-[12px] font-medium text-slate-900 whitespace-nowrap">
                    {d.run_date}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {d.sweeps}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {Number(d.raw_scraped || 0).toLocaleString()}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-800">
                    {d.net_new}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums font-semibold text-[#0f766e]">
                    {d.finalized_total}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {d.apply_count}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {d.watch_count}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-500">
                    {d.discarded_llm}
                  </td>
                  <td className="px-2.5 py-2.5 text-right font-mono tabular-nums text-slate-500">
                    {d.pending_new}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="space-y-2.5">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">Individual sweeps</h2>
          <p className="text-[12.5px] text-slate-500">Recent scraper runs across feeds and ATS boards.</p>
        </div>
        <div className="overflow-x-auto rounded-md border border-slate-200">
          <table className="w-full border-collapse text-left text-[13px]">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-[11.5px] font-medium text-slate-500">
                <th className="px-3.5 py-2">Date</th>
                <th className="px-3.5 py-2">Sources</th>
                <th className="px-3.5 py-2 text-right">Cells</th>
                <th className="px-3.5 py-2 text-right">Raw</th>
                <th className="px-3.5 py-2 text-right">Dupes</th>
                <th className="px-3.5 py-2 text-right">Filtered</th>
                <th className="px-3.5 py-2 text-right">Net-new</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {runs.map((r) => (
                <tr key={r.id} className="hover:bg-slate-50/70">
                  <td className="px-3.5 py-2.5 font-mono text-[12px] text-slate-700 whitespace-nowrap">
                    {r.run_date}
                  </td>
                  <td className="px-3.5 py-2.5 text-[12px] text-slate-600 max-w-md truncate">
                    {(r.sites || []).join(", ")}
                  </td>
                  <td className="px-3.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {r.cells_run}
                  </td>
                  <td className="px-3.5 py-2.5 text-right font-mono tabular-nums text-slate-600">
                    {Number(r.raw_scraped || 0).toLocaleString()}
                  </td>
                  <td className="px-3.5 py-2.5 text-right font-mono tabular-nums text-slate-500">
                    {Number(r.duplicates_skipped || 0).toLocaleString()}
                  </td>
                  <td className="px-3.5 py-2.5 text-right font-mono tabular-nums text-slate-500">
                    {Number(r.filtered_out || 0).toLocaleString()}
                  </td>
                  <td className="px-3.5 py-2.5 text-right font-mono tabular-nums font-semibold text-slate-900">
                    {r.net_new}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
