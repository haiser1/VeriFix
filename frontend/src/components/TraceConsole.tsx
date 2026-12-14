"use client";

import {
  ArrowDown,
  ChevronDown,
  ChevronRight,
  Filter,
  ListFilter,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { StreamState, TraceEvent } from "@/lib/types";
import {
  clockTime,
  formatDuration,
  formatJson,
  nodeLabel,
} from "@/lib/format";

type FilterId = "all" | "errors" | "tools" | "sandbox";

const FILTERS: Array<{ id: FilterId; label: string }> = [
  { id: "all", label: "All" },
  { id: "errors", label: "Errors" },
  { id: "tools", label: "Tools" },
  { id: "sandbox", label: "Sandbox" },
];

function matchesFilter(event: TraceEvent, filter: FilterId): boolean {
  if (filter === "errors") return event.event_type === "error";
  if (filter === "tools") {
    return ["tool_call", "tool_result", "node_start", "node_end"].includes(
      event.event_type,
    );
  }
  if (filter === "sandbox") {
    return ["sandbox_output", "error"].includes(event.event_type);
  }
  return true;
}

function eventClasses(eventType: string): string {
  switch (eventType) {
    case "error":
      return "border-rose-500/30 bg-rose-500/[0.07]";
    case "sandbox_output":
      return "border-violet-500/25 bg-violet-500/[0.05]";
    case "tool_call":
    case "tool_result":
      return "border-sky-500/20 bg-sky-500/[0.04]";
    case "status":
      return "border-amber-500/20 bg-amber-500/[0.04]";
    default:
      return "border-slate-800 bg-slate-900/30";
  }
}

function eventTextClass(eventType: string): string {
  if (eventType === "error") return "text-rose-300";
  if (eventType === "sandbox_output") return "text-violet-300";
  if (eventType === "tool_call" || eventType === "tool_result") {
    return "text-sky-300";
  }
  if (eventType === "status") return "text-amber-300";
  return "text-slate-400";
}

export function TraceConsole({
  events,
  streamState,
  autoFollow,
  onToggleAutoFollow,
}: {
  events: TraceEvent[];
  streamState: StreamState;
  autoFollow: boolean;
  onToggleAutoFollow: () => void;
}) {
  const [filter, setFilter] = useState<FilterId>("all");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const listRef = useRef<HTMLDivElement>(null);

  const visible = useMemo(
    () => events.filter((event) => matchesFilter(event, filter)),
    [events, filter],
  );

  useEffect(() => {
    if (!autoFollow) return;
    const node = listRef.current;
    if (node) {
      node.scrollTop = node.scrollHeight;
    }
  }, [autoFollow, visible.length]);

  const toggleExpanded = (eventId: string) => {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(eventId)) {
        next.delete(eventId);
      } else {
        next.add(eventId);
      }
      return next;
    });
  };

  return (
    <section className="flex h-[520px] min-h-[420px] flex-col rounded-2xl border border-slate-800/80 bg-slate-950/60">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 px-4 py-3">
        <div>
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-200">
            <span
              className={`h-2 w-2 rounded-full ${
                streamState === "connected"
                  ? "animate-pulse bg-emerald-400"
                  : streamState === "connecting" ||
                      streamState === "reconnecting"
                    ? "animate-pulse bg-amber-400"
                    : streamState === "error"
                      ? "bg-rose-400"
                      : "bg-slate-600"
              }`}
            />
            Live trace console
          </h2>
          <p className="mt-0.5 text-xs text-slate-500">
            {visible.length} of {events.length} durable events
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <div className="flex items-center gap-1 rounded-lg bg-slate-900/80 p-1">
            {FILTERS.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setFilter(item.id)}
                aria-pressed={filter === item.id}
                className={`rounded-md px-2 py-1 text-[10px] font-medium transition ${
                  filter === item.id
                    ? "bg-slate-800 text-slate-100"
                    : "text-slate-500 hover:text-slate-300"
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={onToggleAutoFollow}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-[10px] font-medium transition ${
              autoFollow
                ? "border-cyan-500/30 bg-cyan-500/10 text-cyan-200"
                : "border-slate-800 bg-slate-900 text-slate-500 hover:text-slate-300"
            }`}
            title="Auto-scroll to newest event"
          >
            <ArrowDown className="h-3 w-3" />
            Follow
          </button>
        </div>
      </div>

      <div
        ref={listRef}
        className="flex-1 space-y-1.5 overflow-y-auto p-3"
        aria-live="polite"
      >
        {visible.length === 0 ? (
          <div className="flex h-full min-h-[280px] flex-col items-center justify-center gap-2 text-center">
            <Filter className="h-6 w-6 text-slate-700" />
            <p className="text-sm text-slate-500">
              {events.length === 0
                ? "No trace events yet. Start a remediation run."
                : "No events match this filter."}
            </p>
          </div>
        ) : (
          visible.map((event) => {
            const isExpanded = expanded.has(event.event_id);
            const hasData = Object.keys(event.data).length > 0;
            return (
              <div
                key={event.event_id}
                className={`rounded-lg border px-2.5 py-2 transition ${eventClasses(event.event_type)}`}
              >
                <button
                  type="button"
                  onClick={() => hasData && toggleExpanded(event.event_id)}
                  className={`flex w-full items-start gap-2 text-left ${hasData ? "cursor-pointer" : "cursor-default"}`}
                  aria-expanded={hasData ? isExpanded : undefined}
                >
                  <span className="mt-0.5 font-mono text-[10px] text-slate-600">
                    {clockTime(event.timestamp)}
                  </span>
                  <span className="mt-0.5 w-[88px] shrink-0 truncate text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    {nodeLabel(event.node)}
                  </span>
                  <span className="mt-0.5 w-[78px] shrink-0 truncate font-mono text-[10px] text-slate-600">
                    {event.event_type}
                  </span>
                  <span
                    className={`min-w-0 flex-1 text-xs leading-5 ${eventTextClass(event.event_type)}`}
                  >
                    {event.message}
                  </span>
                  <span className="mt-0.5 shrink-0 text-[10px] text-slate-600">
                    {event.attempt > 0 ? `a${event.attempt} · ` : ""}
                    {formatDuration(event.duration_ms)}
                  </span>
                  {hasData ? (
                    isExpanded ? (
                      <ChevronDown className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" />
                    ) : (
                      <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600" />
                    )
                  ) : null}
                </button>
                {isExpanded && hasData ? (
                  <pre className="mt-2 max-h-64 overflow-auto rounded-md border border-slate-800/80 bg-slate-950/80 p-2 font-mono text-[10px] leading-5 text-slate-400">
                    {formatJson(event.data)}
                  </pre>
                ) : null}
              </div>
            );
          })
        )}
      </div>
      <div className="flex items-center justify-between border-t border-slate-800/80 px-4 py-2 text-[10px] uppercase tracking-wider text-slate-600">
        <span className="inline-flex items-center gap-1.5">
          <ListFilter className="h-3 w-3" />
          PostgreSQL-backed replay
        </span>
        <span>{streamState}</span>
      </div>
    </section>
  );
}
