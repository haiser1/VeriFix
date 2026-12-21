"use client";

import {
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  FileDiff,
  GitBranch,
  GitPullRequest,
  ShieldCheck,
  Sparkles,
  Terminal,
} from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { GITHUB_LOGIN_URL } from "@/components/landing/auth";
import { GithubMark } from "@/components/landing/GithubMark";
import { DiffLine } from "@/components/DiffLine";
import { StatusBadge } from "@/components/StatusBadge";
import { VeriFixMark } from "@/components/VeriFixMark";
import { formatDuration, nodeLabel } from "@/lib/format";
import replay from "@/lib/demoReplay.json";

/**
 * Static, read-only replay of one completed bundled run. It renders a checked-in
 * JSON fixture only: no backend call, no cookie, no database, and no sandbox
 * trigger. Signing in launches a private interactive demo workspace instead.
 */
export default function DemoReplayPage() {
  const [copied, setCopied] = useState(false);
  const { incident, run, reproduction, verification } = replay;
  const diffLines = replay.patch_diff.split("\n");
  const additions = diffLines.filter(
    (line) => line.startsWith("+") && !line.startsWith("+++"),
  ).length;
  const deletions = diffLines.filter(
    (line) => line.startsWith("-") && !line.startsWith("---"),
  ).length;

  const copyDiff = async () => {
    try {
      await navigator.clipboard.writeText(replay.patch_diff);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#060a11]">
      <div className="border-b border-cyan-500/25 bg-cyan-500/[0.07]">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-xs text-cyan-100/85 sm:px-6">
          <span className="inline-flex items-center gap-1.5 font-semibold uppercase tracking-[0.14em] text-cyan-200">
            <Sparkles className="h-3.5 w-3.5" />
            Read-only replay
          </span>
          <p className="min-w-0 flex-1">
            A static recording of one completed run ({replay.generated_from}).
            Nothing here is live and no data leaves your browser.
          </p>
          <a
            href={GITHUB_LOGIN_URL}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-lg bg-cyan-300 px-3 py-1.5 text-[11px] font-semibold text-slate-950 transition hover:bg-cyan-200"
          >
            <GithubMark className="h-3.5 w-3.5" />
            Sign in with GitHub
          </a>
        </div>
      </div>

      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-[#060a11]/90 backdrop-blur-xl">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Link
            href="/"
            className="flex items-center gap-3 transition hover:opacity-90"
            aria-label="Back to the VeriFix landing page"
          >
            <span className="relative inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/30 bg-gradient-to-br from-cyan-400/20 to-emerald-400/5 text-cyan-100">
              <VeriFixMark className="h-7 w-7" />
            </span>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-semibold tracking-tight text-slate-100">
                  VeriFix
                </h1>
                <span className="rounded-full border border-slate-800 bg-slate-900 px-2 py-0.5 text-[10px] uppercase tracking-[0.16em] text-slate-500">
                  Demo replay
                </span>
              </div>
              <p className="text-xs text-slate-500">
                {incident.service_name} · {incident.environment} · one completed run
              </p>
            </div>
          </Link>
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-400 transition hover:border-cyan-500/40 hover:text-cyan-200"
          >
            <ArrowLeft className="h-3 w-3" />
            Landing page
          </Link>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-5 px-4 py-6 sm:px-6">
        <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70 p-5">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={run.status} />
            <span className="rounded-full border border-slate-800 bg-slate-900 px-2 py-1 text-[11px] uppercase tracking-wider text-slate-500">
              {incident.source}
            </span>
            <span className="font-mono text-[11px] text-slate-600">
              {incident.incident_id}
            </span>
          </div>
          <h2 className="mt-3 text-xl font-semibold tracking-tight text-slate-100 sm:text-2xl">
            {incident.exception_type}
            <span className="ml-2 font-normal text-slate-400">
              {incident.error_summary}
            </span>
          </h2>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1.5">
              <GitBranch className="h-3.5 w-3.5" />
              <span className="font-mono text-slate-400">{incident.repo_url}</span>
            </span>
            <span>{incident.occurrence_count} occurrences</span>
            <span>
              trace{" "}
              <span className="font-mono text-slate-400">{incident.trace_id}</span>
            </span>
            <span>{run.attempt_count} attempt(s)</span>
          </div>
          <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Metric label="Confidence" value={run.confidence_score.toFixed(2)} detail="heuristic policy" />
            <Metric label="Verification" value={`${verification.tests_passed} passed`} detail={`exit ${verification.exit_code}`} />
            <Metric label="New regressions" value={String(verification.new_regressions)} detail="baseline differential" />
            <Metric label="PR mode" value="Simulated" detail="no GitHub write" />
          </div>
        </section>

        <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
          <div className="border-b border-slate-800/80 px-4 py-3">
            <h2 className="text-sm font-semibold text-slate-200">
              Seven-stage trace
            </h2>
            <p className="mt-0.5 text-xs text-slate-500">
              The same durable events the live console replays, recorded once.
            </p>
          </div>
          <ol className="divide-y divide-slate-800/60">
            {replay.trace.map((event, index) => (
              <li
                key={`${event.node}-${index}`}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-xs"
              >
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-cyan-400/10 text-[10px] font-semibold text-cyan-300">
                  {index + 1}
                </span>
                <span className="w-[92px] shrink-0 truncate text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  {nodeLabel(event.node)}
                </span>
                <span className="w-[96px] shrink-0 font-mono text-[10px] text-slate-600">
                  {event.event_type}
                </span>
                <span className="min-w-0 flex-1 leading-5 text-slate-400">
                  {event.message}
                </span>
                <span className="shrink-0 text-[10px] text-slate-600">
                  {formatDuration(event.duration_ms)}
                </span>
              </li>
            ))}
          </ol>
        </section>

        <div className="grid gap-5 lg:grid-cols-2">
          <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
            <div className="flex items-center gap-2 border-b border-slate-800/80 px-4 py-3">
              <Terminal className="h-4 w-4 text-cyan-300" />
              <div>
                <h2 className="text-sm font-semibold text-slate-200">
                  Reproduction test
                </h2>
                <p className="mt-0.5 text-xs text-slate-500">
                  {reproduction.script_path} · expected{" "}
                  <span className="font-mono text-slate-400">
                    {reproduction.expected_failure}
                  </span>
                </p>
              </div>
            </div>
            <pre className="max-h-72 overflow-auto px-4 py-3 font-mono text-[11px] leading-5 text-slate-400">
              {reproduction.snippet}
            </pre>
          </section>

          <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
            <div className="flex items-center gap-2 border-b border-slate-800/80 px-4 py-3">
              <ShieldCheck className="h-4 w-4 text-emerald-300" />
              <div>
                <h2 className="text-sm font-semibold text-slate-200">
                  Baseline verification
                </h2>
                <p className="mt-0.5 text-xs text-slate-500">
                  {verification.baseline_command} · {verification.stdout}
                </p>
              </div>
            </div>
            <div className="space-y-3 p-4">
              <p className="text-xs leading-6 text-slate-400">
                {verification.summary}
              </p>
              <p className="text-xs leading-6 text-slate-400">
                {replay.patch_summary}
              </p>
              <p className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-emerald-500/[0.07] px-2.5 py-1.5 text-[11px] text-emerald-200">
                <CheckCircle2 className="h-3.5 w-3.5" />
                Human review gate reached
              </p>
            </div>
          </section>
        </div>

        <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
            <div className="flex items-center gap-2">
              <FileDiff className="h-4 w-4 text-cyan-300" />
              <div>
                <h2 className="text-sm font-semibold text-slate-200">
                  Proposed patch
                </h2>
                <p className="mt-0.5 text-xs text-slate-500">
                  +{additions} −{deletions}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => void copyDiff()}
              className="rounded-lg border border-slate-800 bg-slate-900 px-2 py-1.5 text-[10px] font-medium text-slate-400 transition hover:border-slate-700 hover:text-slate-200"
            >
              {copied ? "Copied" : "Copy diff"}
            </button>
          </div>
          <div className="max-h-[360px] overflow-auto rounded-b-2xl bg-[#070b12] py-2 font-mono text-[11px] leading-5">
            {diffLines.map((line, index) => (
              <DiffLine key={`${index}-${line.slice(0, 20)}`} line={line} />
            ))}
          </div>
        </section>

        <section className="rounded-2xl border border-cyan-500/30 bg-cyan-500/[0.04]">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
                <GitPullRequest className="h-4 w-4 text-cyan-300" />
                Local pull request preview
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">
                Simulated locally in Demo Mode — no branch or pull request was
                created on GitHub.
              </p>
            </div>
            <span className="rounded-full border border-cyan-400/40 bg-cyan-400/10 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-cyan-200">
              Simulated PR
            </span>
          </div>
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-400">
                <GitBranch className="h-3 w-3" />
                {run.branch_name}
              </span>
              <span className="text-sm font-medium text-slate-200">
                {run.pr_title}
              </span>
              {replay.showcase_pr_url ? (
                <a
                  href={replay.showcase_pr_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] text-slate-300 transition hover:border-cyan-500/40 hover:text-cyan-200"
                >
                  <ExternalLink className="h-3 w-3" />
                  View example real PR on GitHub
                </a>
              ) : null}
            </div>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-xl border border-slate-800 bg-slate-900/40 px-3 py-3 font-mono text-[11px] leading-5 text-slate-400">
              {replay.pr_body}
            </pre>
          </div>
        </section>

        <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-6 text-center">
          <h2 className="text-lg font-semibold text-slate-100">
            Run it yourself
          </h2>
          <p className="mx-auto mt-2 max-w-xl text-sm leading-6 text-slate-400">
            Sign in with GitHub to launch a private Demo Workspace: the same
            pipeline, live, with an incident already waiting at the review gate.
          </p>
          <a
            href={GITHUB_LOGIN_URL}
            className="mt-5 inline-flex items-center gap-2 rounded-xl bg-cyan-300 px-5 py-3 text-sm font-semibold text-slate-950 transition hover:bg-cyan-200"
          >
            <GithubMark className="h-4 w-4" />
            Sign in with GitHub
          </a>
        </section>
      </main>
    </div>
  );
}

function Metric({
  label,
  value,
  detail,
}: {
  label: string;
  value: string;
  detail: string;
}) {
  return (
    <div className="rounded-xl border border-slate-800/80 bg-slate-900/40 px-3 py-2.5">
      <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-600">
        {label}
      </p>
      <p className="mt-1 text-base font-semibold text-slate-100">{value}</p>
      <p className="text-[10px] text-slate-500">{detail}</p>
    </div>
  );
}
