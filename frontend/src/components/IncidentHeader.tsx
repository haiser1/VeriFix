"use client";

import {
  ChevronDown,
  Clock3,
  ExternalLink,
  GitBranch,
  GitPullRequest,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Radio,
  Square,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";

import type { Incident, RemediationRun, StreamState } from "@/lib/types";
import {
  ACTIVE_STATUSES,
  formatDuration,
  relativeTime,
  shortId,
  statusLabel,
} from "@/lib/format";
import { CopyButton } from "./CopyButton";
import { StatusBadge } from "./StatusBadge";

const STREAM_COPY: Record<StreamState, string> = {
  idle: "No stream",
  connecting: "Connecting",
  connected: "Live stream",
  reconnecting: "Reconnecting",
  done: "Run complete",
  error: "Stream offline",
};

export function IncidentHeader({
  incident,
  runs,
  selectedRun,
  onRunChange,
  onStart,
  onRetry,
  onStop,
  onResume,
  onRefresh,
  busy,
  streamState,
  detailReady,
}: {
  incident: Incident;
  runs: RemediationRun[];
  selectedRun: RemediationRun | null;
  onRunChange: (runId: string) => void;
  onStart: () => void;
  onRetry: (mode: "failed" | "full") => void;
  onStop: () => void;
  onResume: () => void;
  onRefresh: () => void;
  busy: boolean;
  streamState: StreamState;
  detailReady: boolean;
}) {
  const [retryOpen, setRetryOpen] = useState(false);
  const [clockNow, setClockNow] = useState<number | null>(null);
  const retryMenuRef = useRef<HTMLDivElement>(null);
  const status = selectedRun?.status ?? incident.status;
  const hasBlockingRun = runs.some(
    (run) =>
      ACTIVE_STATUSES.has(run.status) || run.status === "awaiting_approval",
  );
  const incidentBlocked =
    ACTIVE_STATUSES.has(incident.status) ||
    incident.status === "awaiting_approval";
  const canRetry =
    detailReady &&
    !hasBlockingRun &&
    selectedRun !== null &&
    ["escalated", "failed", "interrupted"].includes(selectedRun.status);
  const canStop =
    detailReady &&
    selectedRun !== null &&
    ACTIVE_STATUSES.has(selectedRun.status) &&
    selectedRun.status !== "paused";
  const canResume =
    detailReady && selectedRun !== null && selectedRun.status === "paused";
  const canStart =
    detailReady &&
    selectedRun === null &&
    !hasBlockingRun &&
    !incidentBlocked;
  const elapsed = selectedRun?.started_at
    ? new Date(
        selectedRun.finished_at ?? new Date().toISOString(),
      ).getTime() - new Date(selectedRun.started_at).getTime()
    : null;
  const isQueued = status === "queued";
  const isRunning = ["triaging", "reproducing", "patching", "verifying"].includes(
    status,
  );
  const queueLimit = selectedRun?.queue_max_concurrent ?? null;
  const queuedAt = selectedRun ? Date.parse(selectedRun.created_at) : Number.NaN;
  const queuedForMs =
    isQueued && clockNow !== null && Number.isFinite(queuedAt)
      ? Math.max(0, clockNow - queuedAt)
      : null;

  useEffect(() => {
    if (!isQueued) {
      setClockNow(null);
      return;
    }
    setClockNow(Date.now());
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [isQueued]);

  useEffect(() => {
    if (!retryOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!retryMenuRef.current?.contains(event.target as Node)) {
        setRetryOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setRetryOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [retryOpen]);

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/70">
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-800/80 px-5 py-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={status} pulse={isQueued || isRunning} />
            <span className="rounded-full border border-slate-800 bg-slate-900 px-2 py-1 text-[11px] uppercase tracking-wider text-slate-500">
              {incident.source}
            </span>
            <span className="inline-flex items-center gap-1 font-mono text-[11px] text-slate-600">
              {shortId(incident.incident_id, 12)}
              <CopyButton
                value={incident.incident_id}
                label="incident ID"
                className="text-slate-500"
              />
            </span>
          </div>
          <h1 className="mt-2 text-xl font-semibold tracking-tight text-slate-100 sm:text-2xl">
            {incident.exception_type}
            <span className="ml-2 font-normal text-slate-400">
              {incident.error_summary}
            </span>
          </h1>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-slate-500">
            <span className="inline-flex items-center gap-1.5">
              <GitBranch className="h-3.5 w-3.5" />
              <span className="font-mono text-slate-400">{incident.repo_url}</span>
            </span>
            <span>Service {incident.service_name}</span>
            <span>Env {incident.environment}</span>
            <span>Last seen {relativeTime(incident.last_seen_at)}</span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onRefresh}
            disabled={busy}
            className="inline-flex items-center gap-2 rounded-xl border border-slate-800 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-300 transition hover:border-slate-700 hover:text-white disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} />
            Refresh
          </button>
          {selectedRun?.pr_url ? (
            <a
              href={selectedRun.pr_url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-2 rounded-xl border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs font-semibold text-cyan-200 transition hover:bg-cyan-500/20"
            >
              <GitPullRequest className="h-3.5 w-3.5" />
              Pull request
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : null}
          {canStart ? (
            <button
              type="button"
              onClick={onStart}
              disabled={busy}
              className="inline-flex items-center gap-2 rounded-xl bg-cyan-400 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-cyan-300 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              Run remediation
            </button>
          ) : null}
          {canStop ? (
            <button
              type="button"
              onClick={onStop}
              disabled={busy}
              className="inline-flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-xs font-semibold text-rose-200 transition hover:bg-rose-500/20 disabled:opacity-50"
            >
              <Square className="h-3.5 w-3.5" />
              Stop remediation
            </button>
          ) : null}
          {canResume ? (
            <button
              type="button"
              onClick={onResume}
              disabled={busy}
              className="inline-flex items-center gap-2 rounded-xl bg-amber-400 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5" />
              Resume remediation
            </button>
          ) : null}
          {canRetry ? (
            <div ref={retryMenuRef} className="relative">
              <button
                type="button"
                aria-haspopup="menu"
                aria-expanded={retryOpen}
                onClick={() => setRetryOpen((open) => !open)}
                disabled={busy}
                className="inline-flex items-center gap-2 rounded-xl bg-amber-400 px-3.5 py-2 text-xs font-semibold text-slate-950 transition hover:bg-amber-300 disabled:opacity-50"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Retry
                <ChevronDown
                  className={`h-3.5 w-3.5 transition ${retryOpen ? "rotate-180" : ""}`}
                />
              </button>
              {retryOpen ? (
                <div
                  role="menu"
                  className="absolute right-0 z-50 mt-2 w-64 rounded-xl border border-slate-700 bg-slate-950 p-1.5 shadow-2xl shadow-black/50"
                >
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setRetryOpen(false);
                      onRetry("failed");
                    }}
                    disabled={busy}
                    className="w-full rounded-lg px-3 py-2 text-left text-xs text-slate-200 transition hover:bg-slate-900 disabled:opacity-50"
                  >
                    <span className="block font-semibold">
                      Retry failed pipeline
                    </span>
                    <span className="mt-0.5 block text-[11px] text-slate-500">
                      Resume from the last failed stage
                    </span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setRetryOpen(false);
                      onRetry("full");
                    }}
                    disabled={busy}
                    className="w-full rounded-lg px-3 py-2 text-left text-xs text-slate-200 transition hover:bg-slate-900 disabled:opacity-50"
                  >
                    <span className="block font-semibold">
                      Retry entire pipeline
                    </span>
                    <span className="mt-0.5 block text-[11px] text-slate-500">
                      Restart from triage in a new run
                    </span>
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      <div className="grid grid-cols-2 divide-x divide-slate-800/80 border-b border-slate-800/80 md:grid-cols-4">
        <Metric
          label="Confidence"
          value={
            selectedRun ? selectedRun.confidence_score.toFixed(2) : "—"
          }
          detail={selectedRun ? statusLabel(selectedRun.status) : "not started"}
        />
        <Metric
          label="Attempts"
          value={selectedRun ? String(selectedRun.attempt_count) : "0"}
          detail="patch → verify cycles"
        />
        <Metric
          label="Trace events"
          value={selectedRun ? String(selectedRun.event_count) : "0"}
          detail="durable audit records"
        />
        <Metric
          label={isQueued ? "Queue wait" : "Elapsed"}
          value={
            isQueued
              ? formatQueueWait(queuedForMs)
              : elapsed === null
                ? "—"
                : formatDuration(Math.max(0, elapsed))
          }
          detail={
            isQueued
              ? queueLimit !== null
                ? `${queueLimit} concurrent runs max`
                : "waiting for a worker"
              : selectedRun
                ? shortId(selectedRun.run_id, 10)
                : "no run"
          }
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
        <div className="flex flex-wrap items-center gap-2">
          {runs.length > 1 ? (
            <label className="inline-flex items-center gap-2 text-xs text-slate-500">
              Run
              <select
                value={selectedRun?.run_id ?? ""}
                onChange={(event) => onRunChange(event.target.value)}
                className="rounded-lg border border-slate-800 bg-slate-900 px-2 py-1.5 text-xs text-slate-200 outline-none focus:border-cyan-500/60"
              >
                {runs.map((run) => (
                  <option key={run.run_id} value={run.run_id}>
                    {shortId(run.run_id, 8)} · {statusLabel(run.status)} ·{" "}
                    {relativeTime(run.created_at)}
                  </option>
                ))}
              </select>
            </label>
          ) : selectedRun ? (
            <span className="inline-flex items-center gap-1 text-xs text-slate-500">
              Run{" "}
              <span className="font-mono text-slate-400">
                {shortId(selectedRun.run_id, 12)}
              </span>
              <CopyButton
                value={selectedRun.run_id}
                label="run ID"
                className="text-slate-500"
              />
            </span>
          ) : (
            <span className="text-xs text-slate-500">
              No remediation run yet
            </span>
          )}
          {selectedRun?.branch_name ? (
            <span className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-500">
              <GitBranch className="h-3 w-3" />
              {selectedRun.branch_name}
            </span>
          ) : null}
        </div>
        <span className="inline-flex items-center gap-2 text-[11px] uppercase tracking-wider text-slate-500">
          <Radio
            className={`h-3.5 w-3.5 ${
              streamState === "connected"
                ? "text-emerald-400"
                : streamState === "connecting" || streamState === "reconnecting"
                  ? "animate-pulse text-amber-400"
                  : streamState === "error"
                    ? "text-rose-400"
                    : "text-slate-600"
            }`}
          />
          {STREAM_COPY[streamState]}
        </span>
      </div>

      {isQueued || isRunning ? (
        <div className="border-t border-sky-500/20 bg-sky-500/[0.06] px-5 py-3 text-sky-100">
          <p className="flex items-center gap-2 text-sm font-medium">
            {isQueued ? (
              <Clock3 className="h-4 w-4 text-sky-300" />
            ) : (
              <Loader2 className="h-4 w-4 animate-spin text-sky-300" />
            )}
            {isQueued
              ? "Waiting in the remediation queue"
              : "Remediation is running"}
          </p>
          <p className="mt-1 text-xs leading-5 text-sky-200/70">
            {isQueued
              ? "This run starts automatically when a worker slot opens."
              : "This may take a few minutes while the agents work through the pipeline."}{" "}
            You can leave this page or close the browser; it continues in the
            background on the server and the results will be here when you
            return.
            {isQueued && queueLimit !== null
              ? ` Up to ${queueLimit} remediation runs execute at once.`
              : ""}
            {isQueued && queuedForMs !== null
              ? ` Waiting ${formatQueueWait(queuedForMs)}.`
              : ""}
          </p>
        </div>
      ) : null}
      {status === "escalated" || status === "failed" ? (
        <div className="border-t border-rose-500/20 bg-rose-500/[0.06] px-5 py-3 text-sm text-rose-200">
          {selectedRun?.failure_reason || incident.failure_reason || "Remediation escalated."}
        </div>
      ) : null}
      {status === "awaiting_approval" ? (
        <div className="border-t border-amber-500/20 bg-amber-500/[0.06] px-5 py-3 text-sm text-amber-200">
          Verification passed. A human reviewer must approve or reject the proposed patch.
        </div>
      ) : null}
      {status === "paused" ? (
        <div className="border-t border-amber-500/20 bg-amber-500/[0.06] px-5 py-3 text-sm text-amber-200">
          Remediation is paused. Resume to continue from the saved checkpoint.
        </div>
      ) : null}
    </section>
  );
}

function formatQueueWait(milliseconds: number | null): string {
  if (milliseconds === null) {
    return "—";
  }
  const seconds = Math.floor(milliseconds / 1000);
  if (seconds < 60) {
    return `${seconds}s`;
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m ${seconds % 60}s`;
  }
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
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
    <div className="px-5 py-3">
      <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-600">
        {label}
      </p>
      <p className="mt-1 text-lg font-semibold text-slate-100">{value}</p>
      <p className="text-[11px] text-slate-500">{detail}</p>
    </div>
  );
}
