"use client";

import {
  Background,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type OnNodesChange,
} from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Activity, Check, Circle, Hand, Info, X } from "lucide-react";

import type { RemediationRun, TraceEvent } from "@/lib/types";
import {
  formatDuration,
  safeNumber,
  safeString,
  shortId,
  statusLabel,
} from "@/lib/format";

type PhaseState = "pending" | "active" | "done" | "waiting" | "error";

interface AgentNodeData extends Record<string, unknown> {
  label: string;
  subtitle: string;
  state: PhaseState;
  description: string;
  events: TraceEvent[];
}

type AgentFlowNode = Node<AgentNodeData, "agent">;

const PHASES = [
  { id: "ingest", label: "Ingest", subtitle: "Webhook" },
  { id: "triage", label: "Triage", subtitle: "Root cause" },
  { id: "reproduce", label: "Reproduce", subtitle: "Sandbox test" },
  { id: "patch", label: "Patch", subtitle: "DiffGuard" },
  { id: "verify", label: "Verify", subtitle: "Test suite" },
  { id: "open_pr", label: "Open PR", subtitle: "Draft branch" },
  { id: "review", label: "Human review", subtitle: "Approval gate" },
] as const;

/** Trace nodes that back each pipeline phase, used to build the tooltip. */
const PHASE_NODES: Record<string, string[]> = {
  ingest: ["orchestrator"],
  triage: ["triage"],
  reproduce: ["reproducer"],
  patch: ["patcher"],
  verify: ["verifier"],
  open_pr: ["open_pr"],
  review: ["hitl"],
};

const PHASE_INFO: Record<string, string> = {
  ingest:
    "Webhook payload is scrubbed of secrets, parsed and fingerprinted. A duplicate fingerprint is collapsed into the known incident, otherwise the run is queued.",
  triage:
    "The agent collects code evidence for the stack frames and asks the model for a root-cause hypothesis with a confidence score.",
  reproduce:
    "A failing test is generated from the hypothesis and executed in the sandbox against the untouched repo to prove the bug exists.",
  patch:
    "The model proposes a diff, DiffGuard reviews it, and only an accepted diff is applied to the repo working tree.",
  verify:
    "The patched repo is re-tested in the sandbox. Failing tests send the run back to patch, passing tests let the pipeline continue.",
  open_pr:
    "The branch is pushed and a pull request is opened with the patch plus the failing-to-passing test evidence.",
  review:
    "A human must approve the pull request before the incident can close. A rejection or a timeout escalates the run.",
};

const NODE_TYPES = { agent: AgentNode };

const STATE_STYLES: Record<PhaseState, string> = {
  pending: "border-sky-400/40 bg-sky-400/[0.08] text-sky-100",
  active:
    "border-cyan-400/60 bg-cyan-400/[0.12] text-cyan-100 shadow-[0_0_28px_rgba(34,211,238,0.18)]",
  done: "border-emerald-400/40 bg-emerald-400/[0.08] text-emerald-100",
  waiting:
    "border-amber-400/60 bg-amber-400/[0.12] text-amber-100 shadow-[0_0_28px_rgba(251,191,36,0.14)]",
  error: "border-rose-400/50 bg-rose-400/[0.1] text-rose-100",
};

const STATE_LABEL: Record<PhaseState, string> = {
  pending: "Not started yet",
  active: "Running",
  done: "Completed",
  waiting: "Waiting for a human",
  error: "Failed",
};

const STATE_ICON = {
  pending: Circle,
  active: Activity,
  done: Check,
  waiting: Hand,
  error: X,
};

function latest(events: TraceEvent[], nodes: string[]): TraceEvent | undefined {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (nodes.includes(events[index].node)) {
      return events[index];
    }
  }
  return undefined;
}

function deriveState(
  phaseId: string,
  status: string | null,
  events: TraceEvent[],
): PhaseState {
  if (!status) {
    return "pending";
  }

  const terminal =
    status === "escalated" || status === "failed" || status === "interrupted";

  if (phaseId === "ingest") {
    if (status === "queued") return "active";
    return "done";
  }

  if (phaseId === "review") {
    const decision = latest(events, ["hitl"]);
    if (decision?.event_type === "status") {
      const decisionValue = safeString(
        decision.data.decision,
        "",
      );
      return decisionValue === "approved" ? "done" : "error";
    }
    if (status === "awaiting_approval") return "waiting";
    if (status === "resolved") return "done";
    if (status === "escalated") return "error";
    return "pending";
  }

  const nodeNames =
    phaseId === "reproduce"
      ? ["reproducer"]
      : phaseId === "patch"
        ? ["patcher"]
        : phaseId === "verify"
          ? ["verifier"]
          : phaseId === "triage"
            ? ["triage"]
            : ["open_pr"];

  const relevant = events.filter((event) => nodeNames.includes(event.node));
  const last = relevant[relevant.length - 1];
  if (last) {
    if (last.event_type === "error") return "error";
    if (last.event_type === "node_end") return "done";
    const laterPhaseRan =
      phaseId === "patch" &&
      (events.some((event) => event.node === "verifier") ||
        ["verifying", "awaiting_approval", "resolved"].includes(status));
    const verificationFinished =
      phaseId === "verify" &&
      ["awaiting_approval", "resolved"].includes(status);
    if (laterPhaseRan || verificationFinished) return "done";
    if (terminal) return "error";
    return "active";
  }

  const current =
    (status === "triaging" && phaseId === "triage") ||
    (status === "reproducing" && phaseId === "reproduce") ||
    (status === "patching" && phaseId === "patch") ||
    (status === "verifying" && phaseId === "verify");
  if (current) return "active";

  if (status === "awaiting_approval" || status === "resolved") {
    return "done";
  }

  return "pending";
}

function phaseSubtitle(
  phaseId: string,
  events: TraceEvent[],
  status: string | null,
): string {
  if (phaseId === "ingest" && status === "queued") {
    return "queued for worker";
  }
  if (phaseId === "triage") {
    const end = events.find(
      (event) => event.node === "triage" && event.event_type === "node_end",
    );
    if (end) {
      return `confidence ${safeNumber(end.data.confidence).toFixed(2)}`;
    }
  }
  if (phaseId === "patch") {
    const applied = events.find(
      (event) => event.node === "patcher" && event.event_type === "tool_result",
    );
    if (applied && Array.isArray(applied.data.files_changed)) {
      return `${applied.data.files_changed.length} file(s)`;
    }
  }
  if (phaseId === "verify") {
    const verified = events.find(
      (event) => event.node === "verifier" && event.event_type === "node_end",
    );
    if (verified) return "tests passed";
    const failed = events.find(
      (event) =>
        event.node === "verifier" && event.event_type === "sandbox_output",
    );
    if (failed) return failed.message.toLowerCase().includes("failed") ? "failed" : "passed";
    const lastVerify = latest(events, ["verifier"]);
    if (
      status &&
      ["escalated", "failed", "interrupted"].includes(status) &&
      lastVerify &&
      lastVerify.event_type !== "node_end"
    ) {
      return "failed";
    }
  }
  if (phaseId === "open_pr") {
    const opened = events.find(
      (event) => event.node === "open_pr" && event.event_type === "node_end",
    );
    if (opened) return opened.data.draft === true ? "draft PR" : "PR opened";
  }
  if (phaseId === "review" && status) {
    if (status === "awaiting_approval") return "awaiting decision";
    if (status === "resolved") return "approved";
    if (status === "escalated") return "escalated";
  }
  return PHASES.find((phase) => phase.id === phaseId)?.subtitle ?? "";
}

/** Server-reported phase duration for a completion event, if any. */
function completionDurationMs(event: TraceEvent): number | null {
  const duration = event.duration_ms;
  if (typeof duration !== "number" || !Number.isFinite(duration) || duration < 0) {
    return null;
  }
  return duration;
}

/** Duration reported for one attempt: node_end, else error/retry, else patch result. */
function completionDurationFor(events: TraceEvent[]): number | null {
  for (const type of ["node_end", "error", "retry", "tool_result"]) {
    for (let index = events.length - 1; index >= 0; index -= 1) {
      const event = events[index];
      if (event.event_type !== type) continue;
      const duration = completionDurationMs(event);
      if (duration !== null) return duration;
    }
  }
  return null;
}

/**
 * Total time for a phase: server-reported durations for finished attempts,
 * timestamp spans for attempts without one, and a live ticker for the
 * attempt that is still running.
 */
function phaseTotalMs(
  events: TraceEvent[],
  state: PhaseState,
  nowMs: number,
): number | null {
  if (events.length === 0) return null;
  const byAttempt = new Map<number, TraceEvent[]>();
  for (const event of events) {
    const list = byAttempt.get(event.attempt);
    if (list) {
      list.push(event);
    } else {
      byAttempt.set(event.attempt, [event]);
    }
  }
  const latestAttempt = events[events.length - 1]?.attempt ?? 0;
  let total = 0;
  let measured = false;
  for (const [attempt, attemptEvents] of byAttempt) {
    const completion = completionDurationFor(attemptEvents);
    if (completion !== null) {
      total += completion;
      measured = true;
      continue;
    }
    const timestamps = attemptEvents
      .map((event) => Date.parse(event.timestamp))
      .filter((timestamp) => Number.isFinite(timestamp))
      .sort((left, right) => left - right);
    if (timestamps.length === 0) continue;
    const start = timestamps[0];
    const end =
      attempt === latestAttempt && state === "active"
        ? Math.max(timestamps[timestamps.length - 1], nowMs)
        : timestamps[timestamps.length - 1];
    if (end === start && !(attempt === latestAttempt && state === "active")) continue;
    total += Math.max(0, end - start);
    measured = true;
  }
  return measured ? total : null;
}

export function AgentGraph({
  run,
  status,
  events,
}: {
  run: RemediationRun | null;
  status: string | null;
  events: TraceEvent[];
}) {
  const measured = useRef<Record<string, { width: number; height: number }>>({});
  const handleNodesChange: OnNodesChange<AgentFlowNode> = useCallback(
    (changes) => {
      for (const change of changes.getByType("dimensions")) {
        if (change.dimensions) {
          measured.current[change.id] = change.dimensions;
        }
      }
    },
    [],
  );

  const nodes = useMemo<AgentFlowNode[]>(() => {
    return PHASES.map((phase, index) => ({
      id: phase.id,
      type: "agent",
      position: { x: index * 190, y: 0 },
      measured: measured.current[phase.id],
      data: {
        label: phase.label,
        subtitle: phaseSubtitle(phase.id, events, status),
        state: deriveState(phase.id, status, events),
        description: PHASE_INFO[phase.id],
        events: events.filter((event) =>
          PHASE_NODES[phase.id].includes(event.node),
        ),
      },
      draggable: false,
      selectable: false,
    }));
  }, [events, status]);

  const edges = useMemo<Edge[]>(
    () =>
      PHASES.slice(0, -1).map((phase, index) => {
        const nextState = nodes[index + 1]?.data.state;
        const animated = nextState === "active" || nextState === "waiting";
        return {
          id: `${phase.id}-${PHASES[index + 1].id}`,
          source: phase.id,
          target: PHASES[index + 1].id,
          animated,
          style: {
            stroke:
              nextState === "active"
                ? "#22d3ee"
                : nextState === "waiting"
                  ? "#fbbf24"
                  : nextState === "error"
                    ? "#fb7185"
                    : nextState === "done"
                      ? "#34d399"
                      : nextState === "pending"
                        ? "#38bdf8"
                        : "#1e293b",
            strokeWidth: 1.5,
          },
        };
      }),
    [nodes],
  );

  return (
    <section className="rounded-2xl border border-slate-800/80 bg-slate-950/60 p-4">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3 px-1">
        <div>
          <h2 className="text-sm font-semibold text-slate-200">Agent execution graph</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            LangGraph remediation pipeline with a mandatory human approval gate.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[10px] uppercase tracking-wider text-slate-500">
          <Legend state="done" label="Complete" />
          <Legend state="active" label="Running" />
          <Legend state="waiting" label="Review" />
          <Legend state="pending" label="Not started" />
          <Legend state="error" label="Escalated" />
        </div>
      </div>
      <div className="h-[340px] rounded-xl border border-slate-800/60 bg-[radial-gradient(circle_at_50%_20%,rgba(14,116,144,0.08),transparent_55%)]">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          onNodesChange={handleNodesChange}
          fitView
          fitViewOptions={{ padding: 0.18 }}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          panOnDrag={false}
          zoomOnScroll={false}
          minZoom={0.25}
          maxZoom={1.4}
          proOptions={{ hideAttribution: false }}
        >
          <Background gap={20} size={1} color="#1e293b" />
        </ReactFlow>
      </div>
      {run ? (
        <p className="mt-2 px-1 font-mono text-[10px] text-slate-600">
          thread {shortId(run.thread_id, 16)} · {events.length} streamed event(s)
        </p>
      ) : status ? (
        <p className="mt-2 px-1 font-mono text-[10px] text-slate-600">
          pipeline {statusLabel(status)} · waiting for the run trace
        </p>
      ) : null}
    </section>
  );
}

function AgentNode({ data }: NodeProps<AgentFlowNode>) {
  const Icon = STATE_ICON[data.state];
  const [tooltip, setTooltip] = useState<{
    x: number;
    y: number;
    side: "left" | "right";
  } | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const iconRef = useRef<HTMLButtonElement | null>(null);
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const events = data.events;

  useEffect(() => {
    if (!tooltip || data.state !== "active") return;
    setNowMs(Date.now());
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [tooltip, data.state]);

  const openTooltip = () => {
    if (closeTimer.current) {
      clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
    const rect = iconRef.current?.getBoundingClientRect();
    if (!rect) return;
    const side = rect.right > window.innerWidth - 340 ? "left" : "right";
    // Open below the node header so the panel never covers a neighbour's info
    // button, and keep at least 120px of panel inside the viewport.
    const top = Math.max(
      12,
      Math.min(rect.bottom + 8, window.innerHeight - 132),
    );
    setTooltip({ x: rect.left + rect.width / 2, y: top, side });
  };

  const closeTooltip = () => {
    if (closeTimer.current) clearTimeout(closeTimer.current);
    closeTimer.current = setTimeout(() => setTooltip(null), 250);
  };

  const totalMs = phaseTotalMs(events, data.state, nowMs);

  return (
    <>
      {tooltip
        ? createPortal(
            <div
              className="fixed z-50 w-[300px] max-w-[calc(100vw-24px)] overflow-y-auto rounded-xl border border-slate-700 bg-slate-950/95 p-3 text-left shadow-[0_12px_40px_rgba(2,6,23,0.85)] backdrop-blur"
              style={{
                ...(tooltip.side === "right"
                  ? { left: tooltip.x + 12 }
                  : { right: window.innerWidth - tooltip.x + 12 }),
                top: tooltip.y,
                maxHeight: Math.max(120, window.innerHeight - tooltip.y - 12),
              }}
              onMouseEnter={openTooltip}
              onMouseLeave={closeTooltip}
            >
              <div className="flex items-center justify-between gap-2">
                <p className="text-xs font-semibold text-slate-100">{data.label}</p>
                <span className="rounded-full border border-slate-700 px-2 py-0.5 text-[9px] uppercase tracking-wider text-slate-400">
                  {STATE_LABEL[data.state]}
                </span>
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-slate-400">
                {data.description}
              </p>
              <div className="mt-2 flex items-center justify-between rounded-lg border border-slate-800 bg-slate-900/60 px-2 py-1.5 text-[10px]">
                <span className="uppercase tracking-wider text-slate-500">
                  Total execution
                </span>
                <span className="font-mono font-semibold text-cyan-200">
                  {totalMs === null ? "—" : formatDuration(totalMs)}
                </span>
              </div>
              {events.length === 0 ? (
                <p className="mt-2 text-[10px] italic text-sky-300/80">
                  No trace events yet — this phase has not run in the current pipeline.
                </p>
              ) : (
                <ul className="mt-2 space-y-1 border-t border-slate-800 pt-2">
                  {events.map((event) => (
                    <li
                      key={event.event_id}
                      className="flex items-start gap-1.5 text-[10px] leading-snug text-slate-400"
                    >
                      <span
                        className={`mt-0.5 h-1.5 w-1.5 shrink-0 rounded-full ${
                          event.event_type === "error"
                            ? "bg-rose-400"
                            : event.event_type === "node_end"
                              ? "bg-emerald-400"
                              : "bg-sky-400"
                        }`}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="text-slate-300">{event.message}</span>
                        <span className="ml-1 text-slate-600">
                          {event.event_type}
                          {event.duration_ms !== null
                            ? ` · ${formatDuration(event.duration_ms)}`
                            : ""}
                        </span>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>,
            document.body,
          )
        : null}
      <div
        className={`w-[168px] rounded-xl border px-3 py-2.5 backdrop-blur transition ${STATE_STYLES[data.state]}`}
      >
        <Handle
          type="target"
          position={Position.Left}
          className="!h-2 !w-2 !border-0 !bg-slate-700"
        />
        <div className="flex items-center gap-2">
          <span className="rounded-md bg-slate-950/40 p-1">
            <Icon className={`h-3 w-3 ${data.state === "active" ? "animate-pulse" : ""}`} />
          </span>
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold">{data.label}</p>
            <p className="truncate text-[10px] opacity-70">{data.subtitle}</p>
          </div>
          <button
            ref={iconRef}
            type="button"
            aria-label={`About ${data.label}`}
            aria-expanded={tooltip !== null}
            className="pointer-events-auto ml-auto rounded p-0.5 opacity-60 transition hover:opacity-100 focus:opacity-100 focus:outline-none"
            onMouseEnter={openTooltip}
            onMouseLeave={closeTooltip}
            onFocus={openTooltip}
            onBlur={closeTooltip}
          >
            <Info className="h-3 w-3" />
          </button>
        </div>
        <Handle
          type="source"
          position={Position.Right}
          className="!h-2 !w-2 !border-0 !bg-slate-700"
        />
      </div>
    </>
  );
}

function Legend({ state, label }: { state: PhaseState; label: string }) {
  const colors: Record<PhaseState, string> = {
    pending: "bg-sky-400",
    active: "bg-cyan-400",
    done: "bg-emerald-400",
    waiting: "bg-amber-400",
    error: "bg-rose-400",
  };
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={`h-1.5 w-1.5 rounded-full ${colors[state]}`} />
      {label}
    </span>
  );
}
