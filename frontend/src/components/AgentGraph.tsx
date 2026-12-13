"use client";

import {
  Background,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { useMemo } from "react";
import { Activity, Check, Circle, Hand, X } from "lucide-react";

import type { RemediationRun, TraceEvent } from "@/lib/types";
import { safeNumber, safeString, shortId, statusLabel } from "@/lib/format";

type PhaseState = "pending" | "active" | "done" | "waiting" | "error";

interface AgentNodeData extends Record<string, unknown> {
  label: string;
  subtitle: string;
  state: PhaseState;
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

const NODE_TYPES = { agent: AgentNode };

const STATE_STYLES: Record<PhaseState, string> = {
  pending: "border-slate-800 bg-slate-900/80 text-slate-500",
  active:
    "border-cyan-400/60 bg-cyan-400/[0.12] text-cyan-100 shadow-[0_0_28px_rgba(34,211,238,0.18)]",
  done: "border-emerald-400/40 bg-emerald-400/[0.08] text-emerald-100",
  waiting:
    "border-amber-400/60 bg-amber-400/[0.12] text-amber-100 shadow-[0_0_28px_rgba(251,191,36,0.14)]",
  error: "border-rose-400/50 bg-rose-400/[0.1] text-rose-100",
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

export function AgentGraph({
  run,
  status,
  events,
}: {
  run: RemediationRun | null;
  status: string | null;
  events: TraceEvent[];
}) {
  const nodes = useMemo<AgentFlowNode[]>(() => {
    return PHASES.map((phase, index) => ({
      id: phase.id,
      type: "agent",
      position: { x: index * 190, y: 0 },
      data: {
        label: phase.label,
        subtitle: phaseSubtitle(phase.id, events, status),
        state: deriveState(phase.id, status, events),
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
          <Legend state="error" label="Escalated" />
        </div>
      </div>
      <div className="h-[240px] overflow-hidden rounded-xl border border-slate-800/60 bg-[radial-gradient(circle_at_50%_20%,rgba(14,116,144,0.08),transparent_55%)]">
        <ReactFlow
          key={`${run?.run_id ?? "none"}:${status ?? "none"}`}
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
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
  return (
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
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="!h-2 !w-2 !border-0 !bg-slate-700"
      />
    </div>
  );
}

function Legend({ state, label }: { state: PhaseState; label: string }) {
  const colors: Record<PhaseState, string> = {
    pending: "bg-slate-600",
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
