"use client";

import {
  CheckCircle2,
  Clock3,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  XCircle,
} from "lucide-react";
import { useEffect, useState } from "react";

import type { Incident, RemediationRun } from "@/lib/types";

export function HitlPanel({
  incident,
  run,
  busy,
  onDecision,
}: {
  incident: Incident;
  run: RemediationRun | null;
  busy: boolean;
  onDecision: (decision: "approve" | "reject", reason: string) => void;
}) {
  const [reason, setReason] = useState("");

  useEffect(() => {
    setReason("");
  }, [run?.run_id]);

  if (!run) {
    return (
      <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
          <ShieldCheck className="h-4 w-4 text-slate-500" />
          Human approval
        </h2>
        <p className="mt-2 text-xs leading-5 text-slate-500">
          A remediation run must reach the approval gate before a decision can be
          recorded.
        </p>
      </section>
    );
  }

  if (run.status === "awaiting_approval") {
    return (
      <section className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.05]">
        <div className="flex items-center gap-2 border-b border-amber-500/20 px-4 py-3">
          <Clock3 className="h-4 w-4 text-amber-300" />
          <div>
            <h2 className="text-sm font-semibold text-amber-100">
              Human approval required
            </h2>
            <p className="text-[11px] text-amber-200/60">
              Review the diff and verification evidence before deciding.
            </p>
          </div>
        </div>
        <div className="space-y-3 p-4">
          <textarea
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            maxLength={2000}
            rows={3}
            placeholder="Reviewer note (optional for approval, recommended for rejection)…"
            className="w-full resize-none rounded-xl border border-amber-500/20 bg-slate-950/60 px-3 py-2 text-xs leading-5 text-slate-200 outline-none placeholder:text-slate-600 focus:border-amber-400/50"
          />
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecision("approve", reason)}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-400 px-3 py-2.5 text-xs font-semibold text-slate-950 transition hover:bg-emerald-300 disabled:opacity-50"
            >
              <ThumbsUp className="h-3.5 w-3.5" />
              Approve fix
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecision("reject", reason)}
              className="inline-flex items-center justify-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2.5 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/20 disabled:opacity-50"
            >
              <ThumbsDown className="h-3.5 w-3.5" />
              Reject
            </button>
          </div>
          <p className="text-[10px] leading-4 text-amber-200/50">
            {run.pr_mode === "simulated"
              ? "Approval records an auditable decision against the local preview. Nothing is sent to GitHub in Demo Mode."
              : "Approval records an auditable decision. It does not merge the pull request; merging remains a GitHub action."}
          </p>
        </div>
      </section>
    );
  }

  if (run.status === "resolved") {
    return (
      <section className="rounded-2xl border border-emerald-500/30 bg-emerald-500/[0.06] p-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-emerald-100">
          <CheckCircle2 className="h-4 w-4 text-emerald-300" />
          Approved by human review
        </h2>
        <p className="mt-2 text-xs leading-5 text-emerald-100/70">
          {run.failure_reason
            ? run.failure_reason
            : run.pr_mode === "simulated"
              ? "The simulated remediation is approved. The local preview stays in the demo workspace; nothing was sent to GitHub."
              : "The remediation is approved. Review and merge the pull request on GitHub."}
        </p>
      </section>
    );
  }

  if (run.status === "paused") {
    return (
      <section className="rounded-2xl border border-amber-500/30 bg-amber-500/[0.06] p-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-amber-100">
          <Clock3 className="h-4 w-4 text-amber-300" />
          Remediation paused
        </h2>
        <p className="mt-2 text-xs leading-5 text-amber-100/70">
          {run.failure_reason || "Stopped safely. Resume from the header to continue from the saved checkpoint."}
        </p>
      </section>
    );
  }

  if (run.status === "escalated" || run.status === "failed") {
    return (
      <section className="rounded-2xl border border-rose-500/30 bg-rose-500/[0.06] p-4">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-rose-100">
          <XCircle className="h-4 w-4 text-rose-300" />
          Remediation escalated
        </h2>
        <p className="mt-2 text-xs leading-5 text-rose-100/70">
          {run.failure_reason || incident.failure_reason || "The run did not reach approval."}
        </p>
        <p className="mt-2 text-[10px] leading-4 text-rose-200/50">
          Retry from the header to rerun the failed pipeline or the entire remediation.
        </p>
      </section>
    );
  }

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-4">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
        <Clock3 className="h-4 w-4 text-cyan-300" />
        Human approval pending
      </h2>
      <p className="mt-2 text-xs leading-5 text-slate-500">
        The approval gate opens after reproduction, patch, and verification
        complete. Current run status: {run.status}.
      </p>
    </section>
  );
}
