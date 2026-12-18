import { Bug, FileCode, GitPullRequest, ShieldCheck } from "lucide-react";

const PROBLEMS = [
  {
    number: "01",
    title: "An alert shows the symptom",
    Icon: Bug,
    description:
      "A Sentry event points at a failing frame, but it does not prove why the input reached that state or that a proposed change fixes it without side effects.",
  },
  {
    number: "02",
    title: "Context lives in too many places",
    Icon: FileCode,
    description:
      "Responders bounce between the issue, logs and traces, the repository, git history, and a local test environment just to reconstruct what happened.",
  },
  {
    number: "03",
    title: "An unverified patch is a guess",
    Icon: GitPullRequest,
    description:
      "Asking a model for a diff straight from a stack trace can produce plausible code that was never reproduced or tested. You still have to validate it from scratch.",
  },
];

export function ProblemSection() {
  return (
    <section
      id="problem"
      className="relative scroll-mt-20 border-b border-white/[0.06] bg-[#070c16] py-20 sm:py-24"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="max-w-2xl">
          <p className="text-xs font-medium uppercase tracking-[0.22em] text-cyan-300/80">
            The problem
          </p>
          <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
            A stack trace tells you where it broke, not whether a fix is right.
          </h2>
          <p className="mt-3 text-sm leading-6 text-slate-400">
            Production error triage is still largely manual. The slow part is
            not reading the exception — it is rebuilding enough context to
            reproduce the failure, change the right code, and prove the change
            is safe.
          </p>
        </div>

        <div className="mt-10 grid gap-4 md:grid-cols-3">
          {PROBLEMS.map((problem) => (
            <article
              key={problem.number}
              className="relative overflow-hidden rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6"
            >
              <div className="flex items-center justify-between gap-3">
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-rose-300/20 bg-rose-300/[0.06] text-rose-200">
                  <problem.Icon className="h-5 w-5" />
                </span>
                <span className="font-mono text-[11px] tracking-[0.2em] text-slate-600">
                  {problem.number}
                </span>
              </div>
              <h3 className="mt-5 text-base font-semibold text-slate-100">
                {problem.title}
              </h3>
              <p className="mt-2 text-sm leading-6 text-slate-400">
                {problem.description}
              </p>
            </article>
          ))}
        </div>

        <div className="mt-10 grid gap-6 rounded-3xl border border-cyan-300/15 bg-gradient-to-br from-cyan-300/[0.07] via-transparent to-emerald-300/[0.05] p-6 sm:p-8 lg:grid-cols-[minmax(0,0.8fr)_minmax(0,1.2fr)] lg:items-start">
          <div>
            <p className="flex items-center gap-2 text-xs font-medium uppercase tracking-[0.22em] text-cyan-200">
              <ShieldCheck className="h-4 w-4" />
              The idea
            </p>
            <h3 className="mt-3 text-xl font-semibold tracking-tight text-slate-50 sm:text-2xl">
              Close the loop with evidence, not guesswork.
            </h3>
          </div>
          <p className="text-sm leading-7 text-slate-300">
            VeriFix turns an incoming error into a testable claim. It collects
            bounded code and trace evidence, writes a reproduction test, and
            runs it in an isolated copy of the repository. Only when the bug is
            reproduced does a model propose a guarded patch — and a deterministic
            test run decides whether it stays. The result is a pull request with
            the hypothesis, reproduction, diff, and test results attached, for a
            human to approve or reject.
          </p>
        </div>
      </div>
    </section>
  );
}
