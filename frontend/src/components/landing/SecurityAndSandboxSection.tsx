"use client";

import {
  Container,
  GitPullRequest,
  Lock,
  Network,
  UserCheck,
} from "lucide-react";

const ISOLATION_LAYERS = [
  {
    title: "Air-Gapped Network",
    code: 'network_mode="none"',
    Icon: Network,
    description:
      "The container is fully cut off from the internet while AI-generated code runs, with no path to a production database.",
  },
  {
    title: "Zero Credential Injection",
    code: "environment={}",
    Icon: Lock,
    description:
      "GitHub tokens, Sentry keys, and LLM API keys are never injected into the container environment.",
  },
  {
    title: "Ephemeral & Non-Root",
    code: 'user="verifix"',
    Icon: Container,
    description:
      "Runs as a restricted user under strict memory and CPU limits, with all capabilities dropped, and the container is destroyed afterwards.",
  },
  {
    title: "Human-in-the-Loop PR",
    code: "no auto-merge",
    Icon: GitPullRequest,
    description:
      "VeriFix opens the pull request; it never auto-merges into the main branch.",
  },
];

const FACTS = [
  {
    value: "0 Bytes",
    label: "Outbound network from the sandbox",
    detail: "The container runs without network access.",
  },
  {
    value: "5 Ecosystems",
    label: "Python, Node.js, Go, Rust, and Java",
    detail: "Detected automatically from the repository manifests.",
  },
  {
    value: "100%",
    label: "PRs shipped with test evidence",
    detail: "The PR is only opened after the suite is green.",
  },
];

const MANIFESTS = [
  "requirements.txt",
  "pyproject.toml",
  "package.json",
  "go.mod",
];

export function SecurityAndSandboxSection() {
  return (
    <section
      id="security"
      className="border-y border-slate-800/70 bg-slate-950/40 py-20"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="max-w-2xl">
          <p className="text-xs uppercase tracking-[0.22em] text-cyan-300/80">
            Zero-Trust &amp; sandbox
          </p>
          <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-100 sm:text-3xl">
            A repo-aware sandbox, provisioned automatically and run without
            trust
          </h2>
          <p className="mt-3 text-sm leading-6 text-slate-400">
            VeriFix reads your repository&apos;s manifests and runtime version to
            build a matching sandbox image — no hand-written Dockerfile — and
            then runs AI-generated code inside it under strict security
            boundaries.
          </p>
        </div>

        <div className="mt-10 grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
          <div className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6">
            <h3 className="text-base font-semibold text-slate-100">
              Auto-Provisioned Sandbox
            </h3>
            <p className="mt-2 text-sm leading-6 text-slate-400">
              The analyzer reads the repository tree over the GitHub API (no
              full clone), then resolves the runtime version, package manager,
              and native dependencies straight from the manifests it finds.
            </p>
            <ul className="mt-4 flex flex-wrap gap-2">
              {MANIFESTS.map((manifest) => (
                <li
                  key={manifest}
                  className="rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1 font-mono text-[11px] text-slate-300"
                >
                  {manifest}
                </li>
              ))}
            </ul>
            <pre className="mt-5 overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 font-mono text-[11.5px] text-slate-400">
{`$ verifix sandbox provision --repo orders-api
detected: python 3.12 (pyproject.toml)
image:    verifix-sbx-orders-api:a8f91c2e
cached:   layer hit (deps fingerprint match)`}
            </pre>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            {ISOLATION_LAYERS.map((layer) => (
              <article
                key={layer.title}
                className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6"
              >
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-400/25 bg-emerald-400/[0.07] text-emerald-300">
                  <layer.Icon className="h-5 w-5" />
                </span>
                <h3 className="mt-4 text-sm font-semibold text-slate-100">
                  {layer.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {layer.description}
                </p>
                <code className="mt-3 inline-block rounded-md border border-slate-800 bg-slate-900/70 px-2 py-1 font-mono text-[11px] text-cyan-200">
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
              className="rounded-2xl border border-slate-800/80 bg-gradient-to-br from-cyan-500/[0.07] to-emerald-500/[0.03] p-6"
            >
              <p className="text-xl font-semibold tracking-tight text-slate-100">
                {fact.value}
              </p>
              <p className="mt-1 text-sm text-cyan-200/90">{fact.label}</p>
              <p className="mt-2 text-xs leading-5 text-slate-500">
                {fact.detail}
              </p>
            </div>
          ))}
        </div>

        <p className="mt-6 flex items-start gap-2 text-xs leading-5 text-slate-500">
          <UserCheck className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
          These boundaries are enforced server-side in the sandbox orchestrator,
          not just configured in the UI.
        </p>
      </div>
    </section>
  );
}
