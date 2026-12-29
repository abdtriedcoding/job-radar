import * as React from "react";
import { cn } from "../../lib/utils";

export type BadgeTone = "neutral" | "accent" | "ok" | "warn" | "bad";

const tones: Record<BadgeTone, string> = {
  neutral: "bg-slate-100 text-slate-700 border-slate-200/80",
  accent: "bg-teal-50 text-teal-800 border-teal-200/80",
  ok: "bg-emerald-50 text-emerald-800 border-emerald-200/80",
  warn: "bg-amber-50 text-amber-800 border-amber-200/80",
  bad: "bg-red-50 text-red-800 border-red-200/80",
};

export function Badge({
  className,
  tone = "neutral",
  children,
}: {
  className?: string;
  tone?: BadgeTone;
  children: React.ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium leading-tight border whitespace-nowrap",
        tones[tone],
        className
      )}
    >
      {children}
    </span>
  );
}

export function StatusDot({ tone = "neutral" }: { tone?: BadgeTone }) {
  const colors: Record<BadgeTone, string> = {
    neutral: "bg-slate-300",
    accent: "bg-[#0f766e]",
    ok: "bg-emerald-600",
    warn: "bg-amber-500",
    bad: "bg-red-600",
  };
  return <span className={cn("inline-block h-1.5 w-1.5 rounded-full shrink-0", colors[tone])} aria-hidden="true" />;
}
