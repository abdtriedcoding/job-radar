import * as React from "react";
import { Check, Copy } from "lucide-react";
import type { AnswerEntry } from "../types";
import { Button } from "./ui/button";
import { EmptyState } from "./ui/empty-state";

export function AnswersView({
  answers,
  onCopy,
}: {
  answers: AnswerEntry[];
  onCopy: (text: string, label: string) => void;
}) {
  const [copiedIdx, setCopiedIdx] = React.useState<number | null>(null);

  if (!answers.length) {
    return (
      <EmptyState
        title="Answers bank is empty"
        description="Verified answers for application forms will appear here."
      />
    );
  }

  return (
    <div className="p-5 max-w-3xl">
      <div className="divide-y divide-slate-200 rounded-md border border-slate-200 bg-white">
        {answers.map((item, idx) => {
          const isCopied = copiedIdx === idx;
          return (
            <div key={item.label} className="flex items-start justify-between gap-4 p-4">
              <div className="min-w-0 space-y-1">
                <div className="text-[12px] font-medium text-slate-500">{item.label}</div>
                <div className="text-[13.5px] leading-relaxed text-slate-900 whitespace-pre-wrap">
                  {item.value}
                </div>
              </div>
              <Button
                variant="secondary"
                size="sm"
                className="shrink-0"
                onClick={() => {
                  onCopy(item.value, `Copied ${item.label}`);
                  setCopiedIdx(idx);
                  window.setTimeout(() => setCopiedIdx((cur) => (cur === idx ? null : cur)), 1600);
                }}
              >
                {isCopied ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-emerald-700" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" />
                    Copy
                  </>
                )}
              </Button>
            </div>
          );
        })}
      </div>
    </div>
  );
}
