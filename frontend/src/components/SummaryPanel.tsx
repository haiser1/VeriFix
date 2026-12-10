"use client";

import {
  AlertTriangle,
  ExternalLink,
  ShieldCheck,
  Target,
  Wrench,
} from "lucide-react";

import type { Incident, RemediationRun, TraceEvent } from "@/lib/types";
import { safeNumber, safeString } from "@/lib/format";

function latest(events: TraceEvent[], node: string, type?: string) {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (event.node === node && (!type || event.event_type === type)) {
      return event;
    }
  }
  return undefined;
}

export function SummaryPanel({
  incident,
  run,
  events,
}: {
  incident: Incident;
  run: RemediationRun | null;
  events: TraceEvent[];
}) {
  const triage = latest(events, "triage", "node_end");
  const verifier = latest(events, "verifier", "node_end");
  const verifierOutput = latest(events, "verifier", "sandbox_output");
  const suspected = Array.isArray(triage?.data.suspected_files)
    ? (triage.data.suspected_files as string[])
    : [];

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex items-center justify-between border-b border-slate-800/80 px-4 py-3">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
          <Target className="h-4 w-4 text-cyan-300" />
          Root cause & verification
        </h2>
        {run?.pr_url ? (
          <a
            href={run.pr_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-[10px] font-medium text-cyan-300 hover:text-cyan-200"
          >
            Open PR <ExternalLink className="h-3 w-3" />
          </a>
        ) : null}
      </div>

      <div className="space-y-4 p-4">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-600">
            Incident signal
          </p>
          <p className="mt-1 text-sm font-medium text-slate-200">
            {incident.exception_type}: {incident.error_summary}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            {incident.service_name} · {incident.environment} · trace{" "}
            <span className="font-mono">{incident.trace_id ?? "unavailable"}</span>
          </p>
        </div>

        {triage ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-3">
            <div className="flex items-center justify-between gap-2">
              <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-300">
                <AlertTriangle className="h-3.5 w-3.5 text-amber-300" />
                Hypothesis
              </p>
              <span className="text-[10px] text-slate-500">
                confidence {safeNumber(triage.data.confidence).toFixed(2)}
              </span>
            </div>
            <p className="mt-2 text-sm leading-6 text-slate-300">
              {safeString(triage.data.summary, triage.message)}
            </p>
            {safeString(triage.data.root_cause) ? (
              <p className="mt-2 text-xs leading-5 text-slate-400">
                {safeString(triage.data.root_cause)}
              </p>
            ) : null}
            {safeString(triage.data.fix_strategy) ? (
              <div className="mt-3 border-t border-slate-800 pt-2">
                <p className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-600">
                  <Wrench className="h-3 w-3" />
                  Fix strategy
                </p>
                <p className="mt-1 text-xs leading-5 text-slate-400">
                  {safeString(triage.data.fix_strategy)}
                </p>
              </div>
            ) : null}
            {suspected.length ? (
              <div className="mt-3 flex flex-wrap gap-1.5">
                {suspected.map((file) => (
                  <span
                    key={file}
                    className="rounded-md bg-slate-950 px-1.5 py-0.5 font-mono text-[10px] text-slate-500"
                  >
                    {file}
                  </span>
                ))}
              </div>
            ) : null}
          </div>
        ) : (
          <EmptyCopy text="Root cause appears after triage completes." />
        )}

        {verifier || verifierOutput ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-3">
            <div className="flex items-center justify-between gap-2">
              <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-300">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-300" />
                Verification
              </p>
              <span className="text-[10px] text-slate-500">
                {run ? `${Math.round(run.confidence_score * 100)}% confidence` : ""}
              </span>
            </div>
            <p className="mt-2 text-xs leading-5 text-slate-400">
              {verifier?.message ??
                verifierOutput?.message ??
                "Verification has not completed."}
            </p>
            {verifierOutput ? (
              <div className="mt-2 flex flex-wrap gap-2 text-[10px] text-slate-500">
                <span>exit {safeNumber(verifierOutput.data.exit_code, -1)}</span>
                {Array.isArray(verifierOutput.data.new_failures) ? (
                  <span>
                    {verifierOutput.data.new_failures.length} new failure(s)
                  </span>
                ) : null}
                {verifierOutput.data.timed_out === true ? (
                  <span className="text-rose-300">timed out</span>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : (
          <EmptyCopy text="Verification results appear after the sandbox suite runs." />
        )}
      </div>
    </section>
  );
}

function EmptyCopy({ text }: { text: string }) {
  return (
    <div className="rounded-xl border border-dashed border-slate-800 p-4 text-xs text-slate-500">
      {text}
    </div>
  );
}
