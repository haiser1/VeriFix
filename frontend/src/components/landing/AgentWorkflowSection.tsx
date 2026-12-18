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
    tone: "border-rose-300/20 bg-rose-300/[0.06] text-rose-200",
    description:
      "A Sentry webhook or OTLP error payload arrives, is scrubbed of secrets, and is fingerprinted so the same crash folds into one workspace incident instead of many.",
    detail: "Scrubbed payload → deduplicated incident",
  },
  {
    number: "02",
    title: "Triage",
    Icon: Bug,
    tone: "border-cyan-300/20 bg-cyan-300/[0.06] text-cyan-200",
    description:
      "The agent gathers bounded evidence for the stack frames — related files, one git blame window, symbol references, spans, and logs — then states a root-cause hypothesis.",
    detail: "Bounded code and trace evidence → hypothesis",
  },
  {
    number: "03",
    title: "Reproduce",
    Icon: FileCode,
    tone: "border-cyan-300/20 bg-cyan-300/[0.06] text-cyan-200",
    description:
      "A minimal failing test is written into the sandbox copy of the repo. It only counts if it fails with the incident exception type and the expected failure signature.",
    detail: "Failing test in sandbox → accepted reproduction",
  },
  {
    number: "04",
    title: "Patch",
    Icon: RefreshCw,
    tone: "border-cyan-300/20 bg-cyan-300/[0.06] text-cyan-200",
    description:
      "The model proposes a minimal diff. DiffGuard rejects changes that do not apply cleanly, exceed file or size limits, escape the repo, or fail basic checks before the patch lands.",
    detail: "Guarded diff → applied in working tree",
  },
  {
    number: "05",
    title: "Verify",
    Icon: CheckCircle2,
    tone: "border-emerald-300/20 bg-emerald-300/[0.06] text-emerald-200",
    description:
      "The full test suite runs in the offline sandbox. The verdict comes from the exit code, pre-patch baseline, and failing-test set — no model call. Failures send the run back to patch.",
    detail: "Deterministic suite run → green or retry",
  },
  {
    number: "06",
    title: "Draft or ready PR",
    Icon: GitPullRequest,
    tone: "border-emerald-300/20 bg-emerald-300/[0.06] text-emerald-200",
    description:
      "A branch, commit, and pull request are created with the hypothesis, reproduction, diff, and test results in the PR body. Confidence and touched paths decide draft versus ready.",
    detail: "Branch, commit, PR with evidence attached",
  },
  {
    number: "07",
    title: "Human review",
    Icon: UserCheck,
    tone: "border-amber-300/20 bg-amber-300/[0.06] text-amber-200",
    description:
      "The run stops at the approval gate. Approving marks the incident resolved; rejecting escalates it and closes the PR when possible. VeriFix never merges by itself.",
    detail: "Approve or reject → no automatic merge",
  },
];

export function AgentWorkflowSection() {
  return (
    <section
      id="agents"
      className="relative scroll-mt-20 border-b border-white/[0.06] bg-[#060b14] py-20 sm:py-24"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="max-w-2xl">
          <p className="text-xs font-medium uppercase tracking-[0.22em] text-cyan-300/80">
            The pipeline
          </p>
          <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
            A seven-stage loop that can prove itself — or stop.
          </h2>
          <p className="mt-3 text-sm leading-6 text-slate-400">
            VeriFix runs a bounded LangGraph cycle, not an open-ended agent
            chat. A failing test sends the run back to patch; a run that cannot
            reproduce or verify a fix escalates to a human instead of guessing.
          </p>
        </div>

        <div className="mt-10 grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {STAGES.map((stage, index) => (
            <article
              key={stage.number}
              className={`group relative overflow-hidden rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6 transition hover:border-cyan-300/25 ${
                index === STAGES.length - 1
                  ? "md:col-span-2 lg:col-span-3"
                  : ""
              }`}
            >
              <div className="flex items-start gap-4">
                <span
                  className={`inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border ${stage.tone}`}
                >
                  <stage.Icon className="h-5 w-5" />
                </span>
                <div className="min-w-0">
                  <p className="font-mono text-[11px] tracking-[0.2em] text-slate-600">
                    {stage.number}
                  </p>
                  <h3 className="mt-1 text-base font-semibold text-slate-100">
                    {stage.title}
                  </h3>
                  <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-400">
                    {stage.description}
                  </p>
                  <p className="mt-4 inline-flex items-start gap-1.5 rounded-md border border-white/[0.07] bg-white/[0.03] px-2.5 py-1 text-[11px] leading-5 text-slate-400">
                    <ShieldCheck className="mt-0.5 h-3 w-3 shrink-0 text-emerald-300" />
                    {stage.detail}
                  </p>
                </div>
              </div>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}
