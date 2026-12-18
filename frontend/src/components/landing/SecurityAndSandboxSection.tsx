import {
  Container,
  GitPullRequest,
  Lock,
  Network,
  ShieldCheck,
} from "lucide-react";

const ISOLATION_LAYERS = [
  {
    title: "Offline execution",
    code: 'network_mode="none"',
    Icon: Network,
    description:
      "Patch and test execution runs with no outbound network access, so repository code cannot reach the internet or external services.",
  },
  {
    title: "No credential injection",
    code: "environment={}",
    Icon: Lock,
    description:
      "GitHub, Sentry, LLM, database, and encryption secrets never enter the sandbox environment or command line.",
  },
  {
    title: "Non-root and ephemeral",
    code: 'user="verifix"',
    Icon: Container,
    description:
      "The container runs as a restricted user with memory and CPU limits and dropped capabilities, and is removed after each run.",
  },
  {
    title: "Human approval gate",
    code: "no auto-merge",
    Icon: GitPullRequest,
    description:
      "VeriFix opens the pull request with evidence attached. A person decides whether to approve, reject, or merge it.",
  },
];

const FACTS = [
  {
    value: 'network_mode="none"',
    label: "Sandbox test execution",
    detail: "Outbound network access is disabled while tests run.",
  },
  {
    value: "Python · Node · Go",
    label: "Auto-provisioned manifests",
    detail:
      "Rust and Java also have executable smoke coverage; other ecosystems may need a project image.",
  },
  {
    value: "No auto-merge",
    label: "Human decision required",
    detail:
      "A draft or ready PR is opened based on confidence and touched files; merging stays manual.",
  },
];

const MANIFESTS = [
  "requirements.txt",
  "pyproject.toml",
  ".python-version",
  "package.json",
  ".nvmrc",
  "go.mod",
];

export function SecurityAndSandboxSection() {
  return (
    <section
      id="security"
      className="relative scroll-mt-20 border-b border-white/[0.06] bg-[#070c16] py-20 sm:py-24"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_minmax(0,0.9fr)] lg:items-end">
          <div className="max-w-2xl">
            <p className="text-xs font-medium uppercase tracking-[0.22em] text-emerald-300/80">
              Sandbox &amp; guardrails
            </p>
            <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
              Generated code earns trust inside a contained environment.
            </h2>
            <p className="mt-3 text-sm leading-6 text-slate-400">
              VeriFix reads repository files over the GitHub API — no full clone
              needed for analysis — and provisions a matching sandbox image
              from detected manifests.
            </p>
          </div>
          <div className="rounded-2xl border border-amber-300/15 bg-amber-300/[0.04] p-5">
            <p className="flex items-center gap-2 text-xs font-medium uppercase tracking-[0.18em] text-amber-200">
              <ShieldCheck className="h-4 w-4" />
              Deployment boundary
            </p>
            <p className="mt-2 text-xs leading-6 text-slate-400">
              The backend needs Docker socket access to orchestrate sandboxes,
              so run VeriFix on a trusted host. Private package registries or
              native builds may require providing a project sandbox image.
            </p>
          </div>
        </div>

        <div className="mt-10 grid gap-4 lg:grid-cols-[minmax(0,0.92fr)_minmax(0,1.08fr)]">
          <div className="rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6">
            <h3 className="text-base font-semibold text-slate-100">
              Auto-provisioned sandbox
            </h3>
            <p className="mt-2 text-sm leading-6 text-slate-400">
              Runtime versions, package manager, and native OS packages are
              resolved from repository manifests. Dependency install happens
              while building the image, never during test execution.
            </p>
            <ul className="mt-4 flex flex-wrap gap-2">
              {MANIFESTS.map((manifest) => (
                <li
                  key={manifest}
                  className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 font-mono text-[11px] text-slate-300"
                >
                  {manifest}
                </li>
              ))}
            </ul>
            <pre className="mt-5 overflow-x-auto rounded-xl border border-white/10 bg-black/30 p-4 font-mono text-[11.5px] leading-5 text-slate-400">
{`$ verifix sandbox provision --repo orders-api
repo:      github.com/acme/orders-api
detected:  python 3.12 · pip
image:     verifix-sbx-orders-api:a8f91c2e
cache:     dependency fingerprint hit`}
            </pre>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            {ISOLATION_LAYERS.map((layer) => (
              <article
                key={layer.title}
                className="rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6"
              >
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-300/20 bg-emerald-300/[0.06] text-emerald-200">
                  <layer.Icon className="h-5 w-5" />
                </span>
                <h3 className="mt-4 text-sm font-semibold text-slate-100">
                  {layer.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {layer.description}
                </p>
                <code className="mt-3 inline-block rounded-md border border-white/10 bg-white/[0.03] px-2 py-1 font-mono text-[11px] text-cyan-200">
                  {layer.code}
                </code>
              </article>
            ))}
          </div>
        </div>

        <div className="mt-6 grid gap-4 sm:grid-cols-3">
          {FACTS.map((fact) => (
            <div
              key={fact.label}
              className="rounded-2xl border border-white/[0.07] bg-gradient-to-br from-cyan-300/[0.06] to-emerald-300/[0.02] p-6"
            >
              <p className="font-mono text-sm font-semibold tracking-tight text-slate-100 sm:text-base">
                {fact.value}
              </p>
              <p className="mt-2 text-sm text-cyan-200/90">{fact.label}</p>
              <p className="mt-2 text-xs leading-5 text-slate-500">
                {fact.detail}
              </p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
