"use client";

import { ChevronDown, Map } from "lucide-react";

const STEPS = [
  "Choose a seeded incident from the Demo controls; its run opens automatically.",
  "Watch the agent graph and trace console replay PostgreSQL before switching to the live Redis stream.",
  "Review the verified diff, confidence, retry history, and the GitHub pull request.",
  "Approve or reject the run. Approval never merges; rejection records the reason and closes the PR when credentials allow.",
];

export function DemoWalkthrough() {
  return (
    <details className="group rounded-xl border border-slate-800/80 bg-slate-950/50 px-4 py-2.5 text-xs text-slate-400 open:bg-slate-950/80">
      <summary className="flex cursor-pointer list-none items-center gap-2 font-medium text-slate-300">
        <Map className="h-3.5 w-3.5 text-cyan-300" />
        Judge walkthrough
        <span className="text-[10px] font-normal uppercase tracking-wider text-slate-600">
          4 steps
        </span>
        <ChevronDown className="ml-auto h-3.5 w-3.5 text-slate-600 transition group-open:rotate-180" />
      </summary>
      <ol className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {STEPS.map((step, index) => (
          <li
            key={step}
            className="flex gap-2 rounded-lg border border-slate-800/70 bg-slate-900/40 p-2.5 leading-5"
          >
            <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-cyan-400/10 text-[10px] font-semibold text-cyan-300">
              {index + 1}
            </span>
            {step}
          </li>
        ))}
      </ol>
    </details>
  );
}
