import { ArrowRight, CheckCircle2, ShieldCheck } from "lucide-react";

import { AuthCta } from "./AuthCta";
import { GithubMark } from "./GithubMark";

const GITHUB_REPO_URL = "https://github.com/haiser1/VeriFix";

const RUN_ROWS = [
  {
    label: "incident",
    value: "TypeError in create_order · orders-api",
    status: "ingested",
    dot: "bg-rose-400",
    statusClass: "text-rose-200",
  },
  {
    label: "evidence",
    value: "2 stack frames · trace spans · one blame window",
    status: "bounded",
    dot: "bg-cyan-300",
    statusClass: "text-cyan-200",
  },
  {
    label: "reproduce",
    value: "test_repro.py fails with the expected signature",
    status: "reproduced",
    dot: "bg-emerald-300",
    statusClass: "text-emerald-200",
  },
  {
    label: "patch",
    value: "app/orders.py +3 −2 · DiffGuard passed",
    status: "guarded",
    dot: "bg-cyan-300",
    statusClass: "text-cyan-200",
  },
  {
    label: "verify",
    value: "full suite green · baseline unchanged",
    status: "verified",
    dot: "bg-emerald-300",
    statusClass: "text-emerald-200",
  },
  {
    label: "pull request",
    value: "PR opened with the evidence attached",
    status: "your review",
    dot: "bg-amber-300",
    statusClass: "text-amber-200",
  },
];

function HeroRunPreview() {
  return (
    <div className="relative">
      <div
        aria-hidden
        className="absolute -inset-4 rounded-[2rem] bg-gradient-to-br from-cyan-400/10 via-transparent to-emerald-400/10 blur-2xl"
      />
      <div className="relative overflow-hidden rounded-2xl border border-white/10 bg-[#08101c]/90 shadow-2xl shadow-black/40">
        <div className="flex items-center gap-2 border-b border-white/[0.07] bg-white/[0.025] px-4 py-3">
          <span className="h-2.5 w-2.5 rounded-full bg-rose-500/70" />
          <span className="h-2.5 w-2.5 rounded-full bg-amber-500/70" />
          <span className="h-2.5 w-2.5 rounded-full bg-emerald-500/70" />
          <span className="ml-2 truncate font-mono text-[11px] text-slate-500">
            verifix://incident/inc_7f2a
          </span>
          <span className="ml-auto hidden shrink-0 rounded-full border border-amber-300/25 bg-amber-300/10 px-2 py-0.5 text-[10px] font-medium text-amber-200 sm:inline">
            awaiting human review
          </span>
        </div>

        <div className="space-y-4 p-5">
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className="text-sm font-medium text-slate-100">
                TypeError in create_order
              </p>
              <p className="mt-1 font-mono text-[11px] text-slate-500">
                orders-api · production · Sentry
              </p>
            </div>
            <span className="shrink-0 rounded-md border border-white/10 bg-white/[0.03] px-2 py-1 font-mono text-[10px] uppercase tracking-[0.12em] text-slate-500">
              demo run
            </span>
          </div>

          <ol className="space-y-2">
            {RUN_ROWS.map((row) => (
              <li
                key={row.label}
                className="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2.5"
              >
                <span
                  className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${row.dot}`}
                />
                <div className="min-w-0 flex-1">
                  <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-slate-500">
                    {row.label}
                  </p>
                  <p className="mt-0.5 text-[11px] leading-5 text-slate-300">
                    {row.value}
                  </p>
                </div>
                <span
                  className={`hidden shrink-0 pt-0.5 text-[10px] font-medium sm:block ${row.statusClass}`}
                >
                  {row.status}
                </span>
              </li>
            ))}
          </ol>

          <div className="rounded-xl border border-cyan-300/15 bg-cyan-300/[0.04] p-3">
            <p className="flex items-start gap-2 text-xs leading-5 text-slate-400">
              <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cyan-300" />
              <span>
                <span className="text-slate-200">Illustrative run</span> based on
                the bundled demo service. Verification is deterministic: the
                sandbox exit code, pre-patch baseline, and failing-test set decide
                whether a patch is kept.
              </span>
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}

export function HeroSection() {
  return (
    <section className="relative overflow-hidden border-b border-white/[0.06]">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[radial-gradient(55%_45%_at_18%_0%,rgba(34,211,238,0.14),transparent_65%),radial-gradient(40%_40%_at_90%_10%,rgba(52,211,153,0.10),transparent_70%)]"
      />
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 bg-[linear-gradient(to_right,rgba(148,163,184,0.06)_1px,transparent_1px),linear-gradient(to_bottom,rgba(148,163,184,0.06)_1px,transparent_1px)] bg-[size:52px_52px] [mask-image:linear-gradient(to_bottom,black,transparent_85%)]"
      />

      <div className="relative mx-auto max-w-6xl px-4 pb-16 pt-16 sm:px-6 sm:pb-24 sm:pt-24">
        <div className="grid items-center gap-12 lg:grid-cols-[minmax(0,1.08fr)_minmax(0,0.92fr)]">
          <div>
            <span className="inline-flex items-center gap-2 rounded-full border border-cyan-300/20 bg-cyan-300/[0.06] px-3.5 py-1.5 text-[11px] font-medium uppercase tracking-[0.18em] text-cyan-100">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
              Incident remediation copilot
            </span>

            <h1 className="mt-6 text-4xl font-semibold leading-[1.06] tracking-tight text-slate-50 sm:text-5xl lg:text-[3.25rem]">
              From a Sentry error to a{" "}
              <span className="bg-gradient-to-r from-cyan-200 via-cyan-300 to-emerald-300 bg-clip-text text-transparent">
                tested draft PR
              </span>
              , with evidence at every step.
            </h1>

            <p className="mt-5 max-w-xl text-base leading-7 text-slate-400">
              VeriFix is a self-hosted remediation copilot for GitHub-hosted
              codebases. It ingests Sentry or OpenTelemetry error payloads,
              scrubs secrets and deduplicates incidents, then gathers code and
              trace evidence. A patch is only proposed after a failing test
              reproduces the incident inside an offline sandbox — and nothing is
              merged without your approval.
            </p>

            <div className="mt-8 flex flex-wrap items-center gap-3">
              <AuthCta />
              <a
                href="#how-it-works"
                className="inline-flex items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] px-5 py-3 text-sm font-medium text-slate-200 transition hover:border-cyan-300/30 hover:bg-white/[0.06]"
              >
                See how the loop works
                <ArrowRight className="h-4 w-4" />
              </a>
            </div>

            <ul className="mt-7 flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-400">
              <li className="flex items-center gap-1.5">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300" />
                Draft or ready PR — never auto-merged
              </li>
              <li className="flex items-center gap-1.5">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300" />
                Offline, credential-free sandbox
              </li>
              <li className="flex items-center gap-1.5">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300" />
                Bounded retries; unclear runs escalate
              </li>
              <li>
                <a
                  href={GITHUB_REPO_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center gap-1.5 transition hover:text-cyan-100"
                >
                  <GithubMark className="h-3.5 w-3.5" />
                  Open source · MIT licensed
                </a>
              </li>
            </ul>
          </div>

          <HeroRunPreview />
        </div>
      </div>
    </section>
  );
}
