"use client";

import {
  ChevronRight,
  GitPullRequest,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

type StepId =
  | "ingest"
  | "triage"
  | "reproduce"
  | "patch"
  | "verify"
  | "draft_pr"
  | "review";

interface Step {
  id: StepId;
  label: string;
  title: string;
}

const STEPS: Step[] = [
  { id: "ingest", label: "1. Ingest", title: "1. Ingest — Sentry webhook" },
  { id: "triage", label: "2. Triage", title: "2. Triage — root cause" },
  { id: "reproduce", label: "3. Reproduce", title: "3. Reproduce — failing test" },
  { id: "patch", label: "4. Patch", title: "4. Patch — guarded diff" },
  { id: "verify", label: "5. Verify", title: "5. Verify — full suite" },
  { id: "draft_pr", label: "6. Draft PR", title: "6. Draft PR" },
  { id: "review", label: "7. Human review", title: "7. Human review" },
];

const AUTO_PLAY_MS = 6500;

export function InteractivePipelinePreview() {
  const [index, setIndex] = useState(0);
  const [autoPlay, setAutoPlay] = useState(false);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (!autoPlay) return;
    timer.current = setInterval(() => {
      setIndex((current) => (current + 1) % STEPS.length);
    }, AUTO_PLAY_MS);
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [autoPlay]);

  const step = STEPS[index];

  return (
    <div className="overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-950/70 shadow-[0_0_60px_-25px_rgba(34,211,238,0.35)]">
      <div className="flex items-center gap-2 border-b border-slate-800/80 bg-slate-900/50 px-4 py-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-rose-500/70" />
        <span className="h-2.5 w-2.5 rounded-full bg-amber-500/70" />
        <span className="h-2.5 w-2.5 rounded-full bg-emerald-500/70" />
        <span className="ml-2 truncate font-mono text-[11px] text-slate-500">
          verifix://pipeline/{step.id}
        </span>
        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            onClick={() => setIndex(0)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 px-2.5 py-1 text-[11px] text-slate-400 transition hover:border-slate-700 hover:text-slate-200"
          >
            <RotateCcw className="h-3 w-3" />
            Reset
          </button>
          <button
            type="button"
            onClick={() => setAutoPlay((value) => !value)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-[11px] text-cyan-200 transition hover:bg-cyan-500/20"
          >
            {autoPlay ? (
              <Pause className="h-3 w-3" />
            ) : (
              <Play className="h-3 w-3" />
            )}
            {autoPlay ? "Pause" : "Auto-Play"}
          </button>
        </div>
      </div>

      <div
        role="tablist"
        aria-label="VeriFix pipeline stages"
        className="grid grid-cols-2 gap-2 border-b border-slate-800/80 bg-slate-950/40 p-3 sm:grid-cols-4 lg:grid-cols-7"
      >
        {STEPS.map((item, itemIndex) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={itemIndex === index}
            onClick={() => setIndex(itemIndex)}
            className={`rounded-lg border px-3 py-2 text-left text-xs transition ${
              itemIndex === index
                ? "border-cyan-500/40 bg-cyan-500/10 text-cyan-100"
                : "border-slate-800 bg-slate-900/40 text-slate-400 hover:border-slate-700 hover:text-slate-200"
            }`}
          >
            <span className="block font-medium">{item.label}</span>
          </button>
        ))}
      </div>

      <div className="min-h-[340px] px-4 py-4 font-mono text-[12px] leading-6">
        {step.id === "ingest" ? <IngestPanel /> : null}
        {step.id === "triage" ? <TriagePanel /> : null}
        {step.id === "reproduce" ? <ReproducePanel /> : null}
        {step.id === "patch" ? <PatchPanel /> : null}
        {step.id === "verify" ? <VerifyPanel /> : null}
        {step.id === "draft_pr" ? <PrPanel /> : null}
        {step.id === "review" ? <ReviewPanel /> : null}
      </div>

      <div className="flex items-center justify-between gap-3 border-t border-slate-800/80 bg-slate-900/30 px-4 py-3">
        <p className="text-[11px] text-slate-500">
          Seeded demo scenario: the Promo crash of the bundled orders-api. The
          dashboard injects three seeded crashes — Promo, FX, and Inventory.
        </p>
        <button
          type="button"
          onClick={() => setIndex((current) => (current + 1) % STEPS.length)}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-1.5 text-xs text-slate-300 transition hover:border-cyan-500/40 hover:text-cyan-200"
        >
          Next Stage
          <ChevronRight className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}

function IngestPanel() {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2 font-sans">
        <span className="rounded-md border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 text-[11px] text-rose-200">
          service: orders-api
        </span>
        <span className="rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200">
          environment: production
        </span>
        <span className="rounded-md border border-slate-700 bg-slate-800/60 px-2 py-0.5 text-[11px] text-slate-300">
          release: orders-api@1.4.2
        </span>
      </div>

      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-300">
{`POST /api/v1/webhooks/sentry
exception: TypeError
message:   'NoneType' object is not subscriptable
frames:
  app/main.py:44  create_order_endpoint
  app/orders.py:23 create_order
trace_id: 4f2c…a91e`}
      </pre>

      <p className="font-sans text-[11px] text-slate-500">
        The payload is scrubbed of secrets and fingerprinted (SHA-256 of the
        exception type plus the top three in-app frames). A known fingerprint
        only increments the occurrence count — no duplicate run is queued.
      </p>
    </div>
  );
}

function TriagePanel() {
  return (
    <div className="space-y-3">
      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-300">
{`summary:   optional promo is read as a required dict
root_cause: request.promo["code"] on None
suspected:  app/orders.py
strategy:   read promo defensively, keep discount optional
expected_failure_signature: NoneType object is not subscriptable
confidence: 0.82`}
      </pre>

      <p className="font-sans text-[11px] text-slate-500">
        Triage pulls bounded evidence for the stack frames — related files, one
        git blame window, symbol references — and pulls OTLP spans and logs for
        the trace id, then asks the model for a root-cause hypothesis.
      </p>
    </div>
  );
}

function ReproducePanel() {
  return (
    <div className="space-y-3">
      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-400">
{`$ verifix sandbox exec --image verifix-sbx-orders-api:a8f91c2e \\
    --network none --user verifix --memory 512m --cpus 1

$ pytest tests/test_repro_inc_a1b2c3d4.py -q`}
      </pre>

      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-rose-200/90">
{`tests/test_repro_inc_a1b2c3d4.py::test_create_order_without_promo
>   promo_code = request.promo["code"]
E   TypeError: 'NoneType' object is not subscriptable

1 failed in 0.31s — FAILED (Exit Code 1)`}
      </pre>

      <p className="font-sans text-[11px] text-slate-500">
        The reproduction only counts if it fails for the right reason: the
        incident exception type and the expected failure signature both have to
        match, and infrastructure errors are rejected. Production code is still
        untouched at this point.
      </p>
    </div>
  );
}

function PatchPanel() {
  return (
    <div className="space-y-3">
      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px]">
{`diff --git a/app/orders.py b/app/orders.py
--- a/app/orders.py
+++ b/app/orders.py
@@ -21,7 +21,9 @@ def create_order(request: OrderDraft) -> OrderResult:
     subtotal = sum(item.unit_price_cents * item.quantity for item in request.items)
-    promo_code = request.promo["code"]
-    discount = promo_discount(subtotal, promo_code)
+    promo = request.promo or {}
+    promo_code = promo.get("code")
+    discount = promo_discount(subtotal, promo_code) if promo_code else 0`}
      </pre>

      <p className="font-sans text-[11px] text-slate-500">
        DiffGuard gates the diff before it is applied: it has to pass{" "}
        <span className="text-cyan-200">git apply --check</span>, stay within
        5 files and 512 KB, touch no paths outside the repo, and every changed
        Python file has to parse.
      </p>
    </div>
  );
}

function VerifyPanel() {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2 font-sans">
        <span className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-200">
          exit code 0 — suite green
        </span>
        <span className="rounded-md border border-slate-700 bg-slate-800/60 px-2 py-0.5 text-[11px] text-slate-300">
          0 bytes outbound network
        </span>
      </div>

      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-300">
{`$ python -m pytest -q --tb=short
......F                                  → baseline (before patch)
......F                                  → after patch, repro test now passes
14 passed, 1 failed in 0.31s

verifier: deterministic — exit code, baseline comparison, failure hash`}
      </pre>

      <p className="font-sans text-[11px] text-slate-500">
        Verification is not a model call. The whole suite runs in the sandbox
        and is judged from the exit code, the pre-patch baseline, and the
        failing-test set. If the same failure repeats, or the third attempt
        fails, the run is escalated instead of looping.
      </p>
    </div>
  );
}

function PrPanel() {
  return (
    <div className="space-y-3">
      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-300">
{`branch: fix/verifix-a1b2c3d4
commit: fix: remediate incident a1b2c3d4
title:  fix: TypeError in incident a1b2c3d4
base:   main
body:   root cause · reproduction · patch summary · files changed
        verification · confidence policy`}
      </pre>

      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 font-sans">
        <div className="flex items-start gap-3">
          <GitPullRequest className="mt-0.5 h-5 w-5 shrink-0 text-emerald-300" />
          <div className="min-w-0">
            <p className="text-sm font-medium text-slate-100">
              Draft PR with the evidence attached
            </p>
            <p className="mt-1 text-xs text-slate-400">
              The PR body carries the hypothesis, the reproduction, the diff and
              the test results, so the reviewer does not have to reconstruct
              them.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}

function ReviewPanel() {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2 font-sans">
        <span className="rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200">
          status: awaiting_approval
        </span>
        <span className="rounded-md border border-slate-700 bg-slate-800/60 px-2 py-0.5 text-[11px] text-slate-300">
          no auto-merge
        </span>
      </div>

      <pre className="overflow-x-auto rounded-xl border border-slate-800 bg-black/40 p-4 text-[11.5px] text-slate-300">
{`POST /api/v1/incidents/{id}/approve   → resolved
POST /api/v1/incidents/{id}/reject    → escalated (PR closed when possible)

confidence 0.85 — heuristic policy signal, not a probability`}
      </pre>

      <p className="flex items-center gap-1.5 font-sans text-[11px] text-slate-500">
        <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
        VeriFix opens the pull request and records the decision; merging stays
        a GitHub action.
      </p>
    </div>
  );
}
