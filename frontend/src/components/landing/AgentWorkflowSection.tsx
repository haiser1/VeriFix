"use client";

import {
  Bug,
  CheckCircle2,
  FileCode,
  GitPullRequest,
  Inbox,
  RefreshCw,
  ShieldCheck,
  UserCheck,
} from "lucide-react";

const STAGES = [
  {
    number: "01",
    title: "Ingest",
    Icon: Inbox,
    description:
      "A Sentry webhook (or OTLP payload) arrives, gets scrubbed of secrets and fingerprinted, so the same crash folds into one incident instead of many.",
    detail: "Sentry webhook → one deduplicated incident",
  },
  {
    number: "02",
    title: "Triage",
    Icon: Bug,
    description:
      "The agent gathers bounded evidence for the stack frames — related files, one git blame window, symbol references — plus the trace's spans and logs, then states a root-cause hypothesis.",
    detail: "Code and trace evidence → root-cause hypothesis",
  },
  {
    number: "03",
    title: "Reproduce",
    Icon: FileCode,
    description:
      "A minimal failing test is written into the repo and run in the sandbox. It only counts if it fails with the incident's exception type and the expected failure signature.",
    detail: "Failing test in the sandbox → proven reproduction",
  },
  {
    number: "04",
    title: "Patch",
    Icon: RefreshCw,
    description:
      "The model proposes a minimal diff. DiffGuard rejects anything that does not apply cleanly, touches too many files, or breaks a syntax check — then the patch lands in the working tree.",
    detail: "Guarded diff → applied to the working tree",
  },
  {
    number: "05",
    title: "Verify",
    Icon: CheckCircle2,
    description:
      "The full suite runs again in the sandbox. The verdict comes from the exit code, the pre-patch baseline and the failing-test set — no model involved. Failing tests send the run back to patch.",
    detail: "Deterministic suite run → green, or back to patch",
  },
  {
    number: "06",
    title: "Draft PR",
    Icon: GitPullRequest,
    description:
      "A branch, a commit and a pull request are created with the hypothesis, the reproduction, the diff and the test results written into the PR body.",
    detail: "Branch, commit, PR with the evidence attached",
  },
  {
    number: "07",
    title: "Human review",
    Icon: UserCheck,
    description:
      "The run stops at the approval gate. Approving marks the incident resolved, rejecting escalates it and closes the PR. VeriFix never merges by itself.",
    detail: "Approve or reject → no automatic merge",
  },
];

export function AgentWorkflowSection() {
  return (
    <section id="agents" className="mx-auto max-w-6xl px-4 py-20 sm:px-6">
      <div className="max-w-2xl">
        <p className="text-xs uppercase tracking-[0.22em] text-cyan-300/80">
          The pipeline
        </p>
        <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-100 sm:text-3xl">
          Ingest → Triage → Reproduce → Patch → Verify → Draft PR → Human
          review
        </h2>
        <p className="mt-3 text-sm leading-6 text-slate-400">
          A LangGraph cycle, not a straight line: a failing test sends the run
          back to the patch stage, and any stage that cannot prove itself
          escalates to a human instead of guessing.
        </p>
      </div>

      <div className="mt-10 grid gap-4 sm:grid-cols-2">
        {STAGES.map((stage) => (
          <article
            key={stage.number}
            className="group relative overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6 transition hover:border-cyan-500/30"
          >
            <div className="flex items-start gap-4">
              <span className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-cyan-400/25 bg-cyan-400/[0.07] text-cyan-300">
                <stage.Icon className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <p className="font-mono text-[11px] tracking-[0.2em] text-slate-500">
                  {stage.number}
                </p>
                <h3 className="mt-1 text-base font-semibold text-slate-100">
                  {stage.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {stage.description}
                </p>
                <p className="mt-3 inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900/60 px-2.5 py-1 text-[11px] text-slate-400">
                  <ShieldCheck className="h-3 w-3 text-emerald-400" />
                  {stage.detail}
                </p>
              </div>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
