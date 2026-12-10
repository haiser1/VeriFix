"use client";

import { FlaskConical, Loader2, Sparkles } from "lucide-react";

import type { DemoScenario } from "@/lib/types";

const SCENARIOS: Array<{ id: DemoScenario; label: string; detail: string }> = [
  { id: "promo", label: "Promo crash", detail: "TypeError" },
  { id: "fx", label: "FX crash", detail: "Decimal" },
  { id: "inventory", label: "Inventory", detail: "IndexError" },
];

export function DemoControls({
  busyScenario,
  onSimulate,
}: {
  busyScenario: DemoScenario | null;
  onSimulate: (scenario: DemoScenario) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-cyan-500/20 bg-cyan-500/[0.04] p-1.5">
      <span className="inline-flex items-center gap-1.5 px-1.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-cyan-300/80">
        <Sparkles className="h-3 w-3" />
        Demo
      </span>
      {SCENARIOS.map((scenario) => (
        <button
          key={scenario.id}
          type="button"
          onClick={() => onSimulate(scenario.id)}
          disabled={busyScenario !== null}
          title={`Inject ${scenario.label} (${scenario.detail})`}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-[11px] text-slate-300 transition hover:border-cyan-500/40 hover:text-cyan-200 disabled:opacity-50"
        >
          {busyScenario === scenario.id ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <FlaskConical className="h-3 w-3 text-cyan-300/70" />
          )}
          {scenario.label}
        </button>
      ))}
    </div>
  );
}
