"use client";

import {
  ExternalLink,
  FileText,
  FlaskConical,
  GitBranch,
  GitPullRequest,
} from "lucide-react";

import type { RemediationRun } from "@/lib/types";

/**
 * Pull request panel. A simulated PR renders the full local preview (branch,
 * title, Markdown body) and never links to GitHub; a real PR keeps the
 * existing external link behaviour.
 */
export function PullRequestPanel({
  run,
  diffAvailable,
}: {
  run: RemediationRun | null;
  diffAvailable: boolean;
}) {
  if (!run) return null;

  const simulated = run.pr_mode === "simulated";
  const showcase = run.showcase_pr_url;

  return (
    <section
      className={`rounded-2xl border ${
        simulated
          ? "border-cyan-500/30 bg-cyan-500/[0.04]"
          : "border-slate-800/80 bg-slate-950/60"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
            {simulated ? (
              <FlaskConical className="h-4 w-4 text-cyan-300" />
            ) : (
              <GitPullRequest className="h-4 w-4 text-cyan-300" />
            )}
            {simulated ? "Local PR preview" : "Pull request"}
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            {simulated
              ? "Simulated locally in Demo Mode — no branch or pull request was created on GitHub."
              : "Opened on GitHub for human review. Merging remains a GitHub action."}
          </p>
        </div>
        <span
          className={`rounded-full border px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] ${
            simulated
              ? "border-cyan-400/40 bg-cyan-400/10 text-cyan-200"
              : "border-emerald-400/30 bg-emerald-400/10 text-emerald-300"
          }`}
        >
          {simulated ? "Simulated PR" : "Real PR"}
        </span>
      </div>

      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          {run.branch_name ? (
            <span className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-400">
              <GitBranch className="h-3 w-3" />
              {run.branch_name}
            </span>
          ) : null}
          {run.is_draft ? (
            <span className="rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[10px] uppercase tracking-wider text-slate-400">
              Draft
            </span>
          ) : null}
          {run.pr_url ? (
            <a
              href={run.pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1.5 text-[11px] font-medium text-cyan-200 transition hover:bg-cyan-500/20"
            >
              <GitPullRequest className="h-3 w-3" />
              Open pull request
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : null}
          {showcase ? (
            <a
              href={showcase}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-[11px] font-medium text-slate-300 transition hover:border-cyan-500/40 hover:text-cyan-200"
            >
              <ExternalLink className="h-3 w-3" />
              View example real PR on GitHub
            </a>
          ) : null}
        </div>

        {run.pr_title ? (
          <div>
            <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-600">
              Pull request title
            </p>
            <p className="mt-1 text-sm font-medium text-slate-200">{run.pr_title}</p>
          </div>
        ) : null}

        {run.pr_body ? (
          <details className="group rounded-xl border border-slate-800 bg-slate-900/40">
            <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-xs font-medium text-slate-300">
              <FileText className="h-3.5 w-3.5 text-cyan-300" />
              Pull request description
              <span className="ml-auto text-[10px] uppercase tracking-wider text-slate-600 group-open:hidden">
                show
              </span>
              <span className="ml-auto hidden text-[10px] uppercase tracking-wider text-slate-600 group-open:inline">
                hide
              </span>
            </summary>
            <pre className="max-h-72 overflow-auto whitespace-pre-wrap border-t border-slate-800 px-3 py-3 font-mono text-[11px] leading-5 text-slate-400">
              {run.pr_body}
            </pre>
          </details>
        ) : null}

        <p className="text-[10px] leading-4 text-slate-500">
          {diffAvailable
            ? "The proposed patch and verification summary below are the same evidence a real run would publish."
            : "A verified patch appears in the trace once the Patch node applies a diff."}
        </p>
      </div>
    </section>
  );
}
