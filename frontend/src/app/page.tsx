import Link from "next/link";

import { AgentWorkflowSection } from "@/components/landing/AgentWorkflowSection";
import { GithubMark } from "@/components/landing/GithubMark";
import { AuthCta } from "@/components/landing/AuthCta";
import { HeroSection } from "@/components/landing/HeroSection";
import { HonestScopeSection } from "@/components/landing/HonestScopeSection";
import { IntegrationsSection } from "@/components/landing/IntegrationsSection";
import { InteractivePipelinePreview } from "@/components/landing/InteractivePipelinePreview";
import { Navbar } from "@/components/landing/Navbar";
import { ProblemSection } from "@/components/landing/ProblemSection";
import { SecurityAndSandboxSection } from "@/components/landing/SecurityAndSandboxSection";

const STACK = [
  "FastAPI",
  "LangGraph",
  "Docker",
  "PostgreSQL",
  "Redis",
  "Next.js",
];

export default function LandingPage() {
  return (
    <div className="min-h-screen bg-[#050912] text-slate-200">
      <Navbar />

      <main>
        <HeroSection />
        <ProblemSection />

        <section
          id="how-it-works"
          className="scroll-mt-20 border-b border-white/[0.06] bg-[#060b14] py-20 sm:py-24"
        >
          <div className="mx-auto max-w-6xl px-4 sm:px-6">
            <div className="max-w-2xl">
              <p className="text-xs font-medium uppercase tracking-[0.22em] text-cyan-300/80">
                How it works
              </p>
              <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
                Follow an incident through the loop.
              </h2>
              <p className="mt-3 text-sm leading-6 text-slate-400">
                Step through the pipeline to see what VeriFix ingests, what
                evidence it gathers, and where verification and human approval
                enter. The sample output is illustrative; the policy is the one
                implemented in the repository.
              </p>
            </div>

            <div className="mt-10">
              <InteractivePipelinePreview />
            </div>
          </div>
        </section>

        <AgentWorkflowSection />
        <SecurityAndSandboxSection />
        <IntegrationsSection />
        <HonestScopeSection />

        <section className="relative overflow-hidden border-b border-white/[0.06] bg-[#060b14]">
          <div
            aria-hidden
            className="pointer-events-none absolute inset-0 bg-[radial-gradient(55%_80%_at_50%_100%,rgba(34,211,238,0.12),transparent_70%)]"
          />
          <div className="relative mx-auto max-w-3xl px-4 py-20 text-center sm:px-6">
            <h2 className="text-2xl font-semibold tracking-tight text-slate-50 sm:text-3xl">
              Start with the next error in your queue.
            </h2>
            <p className="mx-auto mt-3 max-w-xl text-sm leading-6 text-slate-400">
              Connect a GitHub repository and a Sentry project, or trigger a
              seeded demo incident. Review the evidence and decide whether the
              patch ships.
            </p>
            <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
              <AuthCta />
              <Link
                href="/demo"
                className="inline-flex items-center justify-center rounded-xl border border-white/10 bg-white/[0.03] px-5 py-3 text-sm font-medium text-slate-200 transition hover:border-cyan-300/30 hover:bg-white/[0.06]"
              >
                View read-only demo
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="bg-[#050912]">
        <div className="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-10 sm:px-6 md:flex-row md:items-center md:justify-between">
          <div>
            <p className="text-sm font-semibold text-slate-200">VeriFix</p>
            <p className="mt-2 max-w-sm text-xs leading-5 text-slate-500">
              A self-hosted incident remediation copilot: reproduce, patch,
              verify, and open a pull request for human review.
            </p>
            <a
              href="https://github.com/haiser1/VeriFix"
              target="_blank"
              rel="noreferrer"
              className="mt-4 inline-flex items-center gap-2 text-xs font-medium text-slate-300 transition hover:text-cyan-100"
            >
              <GithubMark className="h-4 w-4" />
              View source on GitHub
              <span className="text-slate-600">·</span>
              <span className="text-emerald-300">Open source (MIT)</span>
            </a>
          </div>

          <div>
            <p className="text-[11px] uppercase tracking-[0.18em] text-slate-500">
              Stack
            </p>
            <ul className="mt-3 flex flex-wrap gap-2">
              {STACK.map((item) => (
                <li
                  key={item}
                  className="rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 font-mono text-[11px] text-slate-400"
                >
                  {item}
                </li>
              ))}
            </ul>
          </div>
        </div>
      </footer>
    </div>
  );
}
