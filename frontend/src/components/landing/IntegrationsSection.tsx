import {
  ArrowRight,
  Boxes,
  GitPullRequest,
  Plug,
  ShieldCheck,
  Users,
} from "lucide-react";

const INTEGRATIONS = [
  {
    title: "GitHub App + OAuth",
    Icon: GitPullRequest,
    description:
      "Install the GitHub App on selected repositories. OAuth sessions and workspace membership control access; manual PAT mode remains a fallback.",
  },
  {
    title: "Sentry Public Integration",
    Icon: Plug,
    description:
      "Sentry issue webhooks arrive with a verified HMAC-SHA256 signature, while integration tokens are stored encrypted and refreshed before expiry.",
  },
  {
    title: "BYOK LLM APIs",
    Icon: Boxes,
    description:
      "Bring an API key for an OpenAI-compatible endpoint, such as OpenAI, OpenRouter, Groq, Ollama, or a custom gateway. Models are configurable fast and reasoning variants.",
  },
  {
    title: "Workspace isolation",
    Icon: Users,
    description:
      "Projects, incidents, integrations, and run state are scoped per workspace. Requests resolve the caller's active workspace from a signed session.",
  },
];

const ARCHITECTURE = [
  {
    step: "01",
    title: "Sources",
    detail: "Sentry issues and OTLP error payloads enter through authenticated webhooks.",
  },
  {
    step: "02",
    title: "Triage graph",
    detail: "LangGraph coordinates bounded evidence gathering and a root-cause hypothesis.",
  },
  {
    step: "03",
    title: "Repository tools",
    detail: "Host-side GitHub clients read code and open branches, commits, and PRs.",
  },
  {
    step: "04",
    title: "Sandbox",
    detail: "An isolated Docker container runs reproduction tests and the verification suite.",
  },
  {
    step: "05",
    title: "Human gate",
    detail: "You review the evidence in the dashboard and approve or reject the PR.",
  },
];

export function IntegrationsSection() {
  return (
    <section
      id="integrations"
      className="scroll-mt-20 border-b border-white/[0.06] bg-[#060b14] py-20 sm:py-24"
    >
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="max-w-2xl">
          <p className="text-xs font-medium uppercase tracking-[0.22em] text-cyan-300/80">
            Integrations &amp; architecture
          </p>
          <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
            Fits into the tools you already use.
          </h2>
          <p className="mt-3 text-sm leading-6 text-slate-400">
            Bring error payloads in from Sentry or OpenTelemetry, connect a
            GitHub repository, and choose the model provider. Configuration is
            resolved per project with environment defaults as a fallback.
          </p>
        </div>

        <div className="mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {INTEGRATIONS.map((item) => (
            <article
              key={item.title}
              className="rounded-2xl border border-white/[0.07] bg-white/[0.02] p-6"
            >
              <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-300/20 bg-cyan-300/[0.06] text-cyan-200">
                <item.Icon className="h-5 w-5" />
              </span>
              <h3 className="mt-4 text-sm font-semibold text-slate-100">
                {item.title}
              </h3>
              <p className="mt-2 text-sm leading-6 text-slate-400">
                {item.description}
              </p>
            </article>
          ))}
        </div>

        <div className="mt-6 rounded-3xl border border-white/[0.07] bg-white/[0.02] p-6 sm:p-8">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-base font-semibold text-slate-100">
              How the pieces connect
            </h3>
            <span className="inline-flex items-center gap-1.5 text-xs text-slate-500">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-300" />
              Credentials stay on host-side clients
            </span>
          </div>

          <ol className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            {ARCHITECTURE.map((node, index) => (
              <li
                key={node.step}
                className="relative rounded-2xl border border-white/[0.07] bg-[#08101c] p-4"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] tracking-[0.2em] text-cyan-300/70">
                    {node.step}
                  </span>
                  {index < ARCHITECTURE.length - 1 ? (
                    <ArrowRight className="hidden h-3.5 w-3.5 text-slate-700 lg:block" />
                  ) : null}
                </div>
                <p className="mt-2 text-sm font-medium text-slate-200">
                  {node.title}
                </p>
                <p className="mt-1.5 text-xs leading-5 text-slate-500">
                  {node.detail}
                </p>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  );
}
