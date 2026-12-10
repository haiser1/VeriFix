"use client";

import { Check, Copy, FileCode2, FileDiff } from "lucide-react";
import { useMemo, useState } from "react";

import type { RemediationRun, TraceEvent } from "@/lib/types";
import { safeNumber, safeString } from "@/lib/format";

const MAX_RENDERED_LINES = 1000;

export function DiffViewer({
  events,
  run,
}: {
  events: TraceEvent[];
  run: RemediationRun | null;
}) {
  const [copied, setCopied] = useState(false);

  const patch = useMemo(() => {
    for (let index = events.length - 1; index >= 0; index -= 1) {
      const diff = events[index].data.patch_diff;
      if (typeof diff === "string" && diff.trim()) {
        return {
          diff,
          files: Array.isArray(events[index].data.files_changed)
            ? (events[index].data.files_changed as string[])
            : [],
          summary: safeString(events[index].data.patch_summary),
          confidence: safeNumber(events[index].data.confidence),
        };
      }
    }
    return null;
  }, [events]);

  const lines = useMemo(
    () => (patch ? patch.diff.split("\n") : []),
    [patch],
  );
  const additions = lines.filter((line) => line.startsWith("+") && !line.startsWith("+++")).length;
  const deletions = lines.filter((line) => line.startsWith("-") && !line.startsWith("---")).length;
  const truncated = lines.length > MAX_RENDERED_LINES;

  const copyDiff = async () => {
    if (!patch) return;
    try {
      await navigator.clipboard.writeText(patch.diff);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <section className="flex flex-col rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
            <FileDiff className="h-4 w-4 text-cyan-300" />
            Proposed patch
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            {patch
              ? `${patch.files.length} file(s) · +${additions} −${deletions}`
              : "No applied diff in this trace"}
          </p>
        </div>
        {patch ? (
          <button
            type="button"
            onClick={copyDiff}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2 py-1.5 text-[10px] font-medium text-slate-400 transition hover:border-slate-700 hover:text-slate-200"
          >
            {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
            {copied ? "Copied" : "Copy diff"}
          </button>
        ) : null}
      </div>

      {patch ? (
        <>
          <div className="flex flex-wrap items-center gap-1.5 border-b border-slate-800/60 px-4 py-2.5">
            {patch.files.map((file) => (
              <span
                key={file}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900/80 px-2 py-1 font-mono text-[10px] text-slate-400"
              >
                <FileCode2 className="h-3 w-3 text-slate-500" />
                {file}
              </span>
            ))}
            {run ? (
              <span className="ml-auto rounded-md bg-cyan-500/10 px-2 py-1 text-[10px] text-cyan-300">
                {(patch.confidence || run.confidence_score).toFixed(2)} confidence
              </span>
            ) : null}
          </div>
          {patch.summary ? (
            <p className="border-b border-slate-800/60 px-4 py-2.5 text-xs leading-5 text-slate-400">
              {patch.summary}
            </p>
          ) : null}
          <div className="max-h-[360px] overflow-auto rounded-b-2xl bg-[#070b12] py-2 font-mono text-[11px] leading-5">
            {lines.slice(0, MAX_RENDERED_LINES).map((line, index) => (
              <DiffLine key={`${index}-${line.slice(0, 20)}`} line={line} />
            ))}
            {truncated ? (
              <p className="px-3 py-2 font-sans text-[10px] text-amber-300/80">
                Diff truncated at {MAX_RENDERED_LINES} lines. Copy the full diff to inspect it.
              </p>
            ) : null}
          </div>
        </>
      ) : (
        <div className="flex min-h-[180px] flex-col items-center justify-center gap-2 p-6 text-center">
          <FileDiff className="h-6 w-6 text-slate-700" />
          <p className="text-sm text-slate-500">
            A verified patch will appear here after the Patch node applies a diff.
          </p>
        </div>
      )}
    </section>
  );
}

function DiffLine({ line }: { line: string }) {
  const className = line.startsWith("+++") || line.startsWith("---")
    ? "bg-slate-900/80 text-slate-400"
    : line.startsWith("@@")
      ? "bg-cyan-500/[0.06] text-cyan-300"
      : line.startsWith("+")
        ? "bg-emerald-500/[0.08] text-emerald-300"
        : line.startsWith("-")
          ? "bg-rose-500/[0.08] text-rose-300"
          : "text-slate-500";

  return (
    <div className={`whitespace-pre px-3 ${className}`}>
      {line || " "}
    </div>
  );
}
