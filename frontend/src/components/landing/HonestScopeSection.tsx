import { CheckCircle2, Info } from "lucide-react";

const TODAY = [
  "Sentry webhooks, OTLP payloads, secret scrubbing, and deduplication",
  "Bounded evidence gathering, root-cause hypothesis, DiffGuard, and deterministic test verification",
  "Repo-aware Docker sandbox profiles with auto-provisioned Python, Node.js, and Go manifests",
  "GitHub App installation flow, Sentry token refresh, workspace isolation, and encrypted integrations",
  "Live SSE incident trace, diff review, approve/reject controls, and seeded demo scenarios",
];

const LIMITS = [
  "Live model behavior is nondeterministic; the bundled deterministic checks use scripted outputs and do not prove model quality.",
  "Automatic sandbox provisioning is production-tested for Python, Node.js, and Go. Rust and Java have executable smoke coverage; other ecosystems are detection-only or need a custom project image.",
  "Maven and Gradle builds, private package registries, and native system dependencies may require a project-provided sandbox image.",
  "The backend needs Docker socket access, which is powerful host access. Self-host on trusted machines and restrict who can reach it.",
  "VeriFix opens a pull request for human review. It does not auto-merge, and it does not modify production systems.",
];

export function HonestScopeSection() {
  return (
    <section
      id="scope"
      className="scroll-mt-20 border-b border-white/[0.06] bg-[#070c16] py-20 sm:py-24"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="max-w-2xl">
          <p className="text-xs font-medium uppercase tracking-[0.22em] text-amber-300/80">
            Honest scope
          </p>
          <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
            What works today — and where the edges are.
          </h2>
          <p className="mt-3 text-sm leading-6 text-slate-400">
            VeriFix is a working self-hosted prototype built for a hackathon.
            These are the capabilities implemented in this repository and the
            limits worth knowing before you connect a repository.
          </p>
        </div>

        <div className="mt-10 grid gap-4 lg:grid-cols-2">
          <div className="rounded-3xl border border-emerald-300/15 bg-emerald-300/[0.03] p-6 sm:p-8">
            <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100">
              <CheckCircle2 className="h-5 w-5 text-emerald-300" />
              Implemented in this repository
            </h3>
            <ul className="mt-5 space-y-3.5">
              {TODAY.map((item) => (
                <li
                  key={item}
                  className="flex items-start gap-2.5 text-sm leading-6 text-slate-300"
                >
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-300" />
                  {item}
                </li>
              ))}
            </ul>
          </div>

          <div className="rounded-3xl border border-amber-300/15 bg-amber-300/[0.03] p-6 sm:p-8">
            <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100">
              <Info className="h-5 w-5 text-amber-200" />
              Limits and operational notes
            </h3>
            <ul className="mt-5 space-y-3.5">
              {LIMITS.map((item) => (
                <li
                  key={item}
                  className="flex items-start gap-2.5 text-sm leading-6 text-slate-400"
                >
                  <span className="mt-2 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-300/80" />
                  {item}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
