"use client";

import {
  ArrowRight,
  Boxes,
  GitPullRequest,
  Plug,
  ShieldCheck,
  Users,
} from "lucide-react";
import Link from "next/link";

import { AgentWorkflowSection } from "@/components/landing/AgentWorkflowSection";
import { AuthCta } from "@/components/landing/AuthCta";
import { InteractivePipelinePreview } from "@/components/landing/InteractivePipelinePreview";
import { Navbar } from "@/components/landing/Navbar";
import { SecurityAndSandboxSection } from "@/components/landing/SecurityAndSandboxSection";

const PIPELINE = [
  "Ingest",
  "Triage",
  "Reproduce",
  "Patch",
  "Verify",
  "Draft PR",
  "Human review",
];

const VALUE_PROPS = [
  {
    title: "Reproduce First, Patch Second",
    description:
      "No patch is requested until the bug has been reproduced as a failing test. The root cause is proven, not guessed.",
    Icon: GitPullRequest,
  },
  {
    title: "Repo-Aware Docker Sandbox",
    description:
      "The sandbox image is built from your repository's manifests and runtime version, so the tests run in the right environment.",
    Icon: Boxes,
  },
  {
    title: "100% Offline & Zero-Secret Execution",
    description:
      "AI-generated code runs without network access and without any credentials. Tokens are only used on the host side.",
    Icon: ShieldCheck,
  },
];

const INTEGRATIONS = [
  {
    title: "1-Click GitHub App",
    description:
      "Pick repositories granularly through the GitHub App — no manual PAT to create or paste.",
    Icon: GitPullRequest,
  },
  {
    title: "1-Click Sentry Public Integration",
    description:
      "Webhooks and stack traces flow into VeriFix automatically once the Sentry integration is installed.",
    Icon: Plug,
  },
  {
    title: "Multi-Workspace & BYOK LLM",
    description:
      "Keep teams in separate workspaces, and use your own API key for the model of your choice.",
    Icon: Users,
  },
];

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
    <div className="min-h-screen bg-[#060a11] text-slate-200">
      <Navbar />

      <main>
        <section
          id="pipeline"
          className="relative overflow-hidden border-b border-slate-800/70"
        >
          <div
            aria-hidden
            className="pointer-events-none absolute inset-0 bg-[radial-gradient(60%_50%_at_50%_0%,rgba(34,211,238,0.12),transparent_70%)]"
          />
          <div className="relative mx-auto max-w-6xl px-4 py-16 sm:px-6 sm:py-24">
            <div className="mx-auto max-w-3xl text-center">
              <span className="inline-flex items-center gap-2 rounded-full border border-cyan-400/30 bg-cyan-400/[0.07] px-3.5 py-1.5 text-[11px] uppercase tracking-[0.18em] text-cyan-200">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                Autonomous SRE Agent • Zero-Trust Verified
              </span>

              <h1 className="mt-6 text-3xl font-semibold leading-tight tracking-tight text-slate-50 sm:text-5xl">
                From production crash to verified pull request — automatically,
                tested, without touching production.
              </h1>

              <p className="mx-auto mt-5 max-w-2xl text-sm leading-7 text-slate-400 sm:text-base">
                VeriFix captures the stack trace from Sentry, builds a Docker
                sandbox that matches your repository's dependencies, reproduces
                the bug as a failing test, and opens a pull request only after
                the patch has passed the test suite offline.
              </p>

              <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
                <AuthCta />
                <a
                  href="#pipeline-preview"
                  className="inline-flex items-center gap-2 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-3 text-sm font-medium text-slate-300 transition hover:border-slate-700 hover:text-slate-100"
                >
                  Watch the pipeline
                  <ArrowRight className="h-4 w-4" />
                </a>
              </div>

              <ol className="mt-10 flex flex-wrap items-center justify-center gap-2 text-[11px] text-slate-400">
                {PIPELINE.map((stage, index) => (
                  <li key={stage} className="flex items-center gap-2">
                    <span className="rounded-md border border-slate-800 bg-slate-900/60 px-2.5 py-1 font-mono text-slate-300">
                      {stage}
                    </span>
                    {index < PIPELINE.length - 1 ? (
                      <ArrowRight className="h-3 w-3 text-slate-700" />
                    ) : null}
                  </li>
                ))}
              </ol>
            </div>

            <div id="pipeline-preview" className="mt-14 scroll-mt-24">
              <InteractivePipelinePreview />
            </div>
          </div>
        </section>

        <section className="mx-auto max-w-6xl px-4 py-20 sm:px-6">
          <div className="max-w-2xl">
            <p className="text-xs uppercase tracking-[0.22em] text-cyan-300/80">
              Why engineering teams trust it
            </p>
            <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-100 sm:text-3xl">
              Why engineering teams trust VeriFix
            </h2>
          </div>

          <div className="mt-10 grid gap-4 md:grid-cols-3">
            {VALUE_PROPS.map((item) => (
              <article
                key={item.title}
                className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6"
              >
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/25 bg-cyan-400/[0.07] text-cyan-300">
                  <item.Icon className="h-5 w-5" />
                </span>
                <h3 className="mt-4 text-base font-semibold text-slate-100">
                  {item.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {item.description}
                </p>
              </article>
            ))}
          </div>
        </section>

        <AgentWorkflowSection />
        <SecurityAndSandboxSection />

        <section
          id="integrations"
          className="mx-auto max-w-6xl scroll-mt-24 px-4 py-20 sm:px-6"
        >
          <div className="max-w-2xl">
            <p className="text-xs uppercase tracking-[0.22em] text-cyan-300/80">
              Integrations
            </p>
            <h2 className="mt-3 text-2xl font-semibold tracking-tight text-slate-100 sm:text-3xl">
              Connect once, no repeated setup
            </h2>
            <p className="mt-3 text-sm leading-6 text-slate-400">
              GitHub and Sentry connect through the GitHub App and the Sentry
              Public Integration, while workspaces keep each team's data
              isolated.
            </p>
          </div>

          <div className="mt-10 grid gap-4 md:grid-cols-3">
            {INTEGRATIONS.map((item) => (
              <article
                key={item.title}
                className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6"
              >
                <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-emerald-400/25 bg-emerald-400/[0.07] text-emerald-300">
                  <item.Icon className="h-5 w-5" />
                </span>
                <h3 className="mt-4 text-base font-semibold text-slate-100">
                  {item.title}
                </h3>
                <p className="mt-2 text-sm leading-6 text-slate-400">
                  {item.description}
                </p>
              </article>
            ))}
          </div>

          <div className="mt-6 rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6">
            <h3 className="text-sm font-semibold text-slate-100">
              Multi-tenant &amp; multi-workspace
            </h3>
            <p className="mt-2 text-sm leading-6 text-slate-400">
              Each workspace is isolated: incidents, integrations, sandbox
              profiles, and LangGraph checkpoints are separated per tenant. Your
              LLM API key is stored encrypted (BYOK) and never enters the
              sandbox.
            </p>
          </div>
        </section>

        <section className="border-t border-slate-800/70 bg-slate-950/40">
          <div className="mx-auto max-w-6xl px-4 py-20 text-center sm:px-6">
            <h2 className="text-2xl font-semibold tracking-tight text-slate-100 sm:text-3xl">
              Start with the next production crash
            </h2>
            <p className="mx-auto mt-3 max-w-xl text-sm leading-6 text-slate-400">
              Connect GitHub, let VeriFix reproduce the bug and prepare a
              verified patch for you to review.
            </p>
            <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
              <AuthCta />
              <Link
                href="/login"
                className="inline-flex items-center gap-2 rounded-xl border border-slate-800 bg-slate-900/60 px-5 py-3 text-sm font-medium text-slate-300 transition hover:border-slate-700 hover:text-slate-100"
              >
                Sign in manually
                <ArrowRight className="h-4 w-4" />
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-slate-800/70 bg-[#060a11]">
        <div className="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-10 sm:px-6 md:flex-row md:items-center md:justify-between">
          <div>
            <div className="flex items-center gap-2.5">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-cyan-400/30 bg-cyan-400/10 text-cyan-300">
                <ShieldCheck className="h-4 w-4" />
              </span>
              <span className="text-sm font-semibold text-slate-200">VeriFix</span>
            </div>
            <p className="mt-3 max-w-sm text-xs leading-5 text-slate-500">
              Autonomous SRE agent: reproduce, patch, verify, and pull request —
              with zero-trust runtime guardrails.
            </p>
          </div>

          <div>
            <p className="text-[11px] uppercase tracking-[0.18em] text-slate-500">
              Stack
            </p>
            <ul className="mt-3 flex flex-wrap gap-2">
              {STACK.map((item) => (
                <li
                  key={item}
                  className="rounded-md border border-slate-800 bg-slate-900/60 px-2.5 py-1 font-mono text-[11px] text-slate-400"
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
