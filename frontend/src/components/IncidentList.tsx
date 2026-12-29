"use client";

import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Search,
} from "lucide-react";
import { useMemo, useState } from "react";

import type { Incident } from "@/lib/types";
import { ACTIVE_STATUSES, relativeTime, shortId } from "@/lib/format";
import { StatusBadge } from "./StatusBadge";

type Filter = "all" | "active" | "review" | "done";

const FILTERS: Array<{ id: Filter; label: string }> = [
  { id: "all", label: "All" },
  { id: "active", label: "Active" },
  { id: "review", label: "Review" },
  { id: "done", label: "Done" },
];

export function IncidentList({
  incidents,
  total,
  selectedId,
  loading,
  onSelect,
}: {
  incidents: Incident[];
  total: number;
  selectedId: string | null;
  loading: boolean;
  onSelect: (incidentId: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");

  const filtered = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return incidents.filter((incident) => {
      if (filter === "active" && !ACTIVE_STATUSES.has(incident.status)) {
        return false;
      }
      if (filter === "review" && incident.status !== "awaiting_approval") {
        return false;
      }
      if (
        filter === "done" &&
        !["resolved", "escalated", "failed", "interrupted"].includes(
          incident.status,
        )
      ) {
        return false;
      }
      if (!normalized) {
        return true;
      }
      return [
        incident.exception_type,
        incident.error_summary,
        incident.service_name,
        incident.incident_id,
      ]
        .join(" ")
        .toLowerCase()
        .includes(normalized);
    });
  }, [incidents, query, filter]);

  return (
    <aside className="flex h-full min-h-0 flex-col gap-4 overflow-hidden rounded-2xl border border-slate-800/80 bg-slate-950/60 p-4">
      <div className="flex items-end justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.22em] text-slate-500">
            Incident queue
          </p>
          <p className="mt-1 text-2xl font-semibold text-slate-100">
            {total}
            <span className="ml-2 text-xs font-normal uppercase tracking-wider text-slate-500">
              incidents
            </span>
          </p>
        </div>
        <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-400">
          <Clock3 className="h-3 w-3" />
          Live
        </span>
      </div>

      <label className="relative block">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search incidents…"
          className="w-full rounded-xl border border-slate-800 bg-slate-900/80 py-2.5 pl-9 pr-3 text-sm text-slate-200 outline-none transition placeholder:text-slate-600 focus:border-cyan-500/60 focus:ring-2 focus:ring-cyan-500/10"
        />
      </label>

      <div className="grid grid-cols-4 gap-1 rounded-xl bg-slate-900/80 p-1">
        {FILTERS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setFilter(item.id)}
            aria-pressed={filter === item.id}
            className={`rounded-lg px-2 py-1.5 text-[11px] font-medium transition ${
              filter === item.id
                ? "bg-slate-800 text-slate-100 shadow-sm"
                : "text-slate-500 hover:text-slate-300"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto pr-1 [scrollbar-color:rgb(51_65_85)_transparent] [scrollbar-width:thin]">
        {loading && incidents.length === 0 ? (
          <div className="space-y-2">
            {[0, 1, 2].map((item) => (
              <div
                key={item}
                className="h-24 animate-pulse rounded-xl border border-slate-800 bg-slate-900/60"
              />
            ))}
          </div>
        ) : filtered.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-sm text-slate-500">
            No incidents match this view.
          </div>
        ) : (
          filtered.map((incident) => (
            <IncidentCard
              key={incident.incident_id}
              incident={incident}
              selected={incident.incident_id === selectedId}
              onClick={() => onSelect(incident.incident_id)}
            />
          ))
        )}
      </div>
    </aside>
  );
}

function IncidentCard({
  incident,
  selected,
  onClick,
}: {
  incident: Incident;
  selected: boolean;
  onClick: () => void;
}) {
  const active = ACTIVE_STATUSES.has(incident.status);
  const review = incident.status === "awaiting_approval";
  const done = incident.status === "resolved";
  const Icon = done ? CheckCircle2 : review ? AlertTriangle : active ? Activity : Clock3;

  return (
    <button
      type="button"
      onClick={onClick}
      className={`group w-full rounded-xl border p-3 text-left transition ${
        selected
          ? "border-cyan-500/50 bg-cyan-500/[0.07] shadow-[0_0_0_1px_rgba(34,211,238,0.08)]"
          : "border-slate-800/80 bg-slate-900/40 hover:border-slate-700 hover:bg-slate-900/80"
      }`}
    >
      <div className="flex items-start gap-2.5">
        <span
          className={`mt-0.5 rounded-lg border p-1.5 ${
            review
              ? "border-amber-400/20 bg-amber-400/10 text-amber-300"
              : active
                ? "border-cyan-400/20 bg-cyan-400/10 text-cyan-300"
                : done
                  ? "border-emerald-400/20 bg-emerald-400/10 text-emerald-300"
                  : "border-rose-400/20 bg-rose-400/10 text-rose-300"
          }`}
        >
          <Icon className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <p className="truncate text-sm font-semibold text-slate-100">
              {incident.exception_type}
            </p>
            <ChevronRight
              className={`h-3.5 w-3.5 shrink-0 transition ${selected ? "text-cyan-300" : "text-slate-600 group-hover:text-slate-400"}`}
            />
          </div>
          <p className="mt-0.5 line-clamp-2 text-xs leading-5 text-slate-400">
            {incident.error_summary || "No summary"}
          </p>
          {incident.status === "queued" ? (
            <p className="mt-1.5 flex items-center gap-1.5 text-[10px] leading-4 text-sky-300/80">
              <Clock3 className="h-3 w-3 shrink-0" />
              Waiting for a remediation worker slot
            </p>
          ) : null}
          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px] uppercase tracking-wider text-slate-500">
            <span className="rounded-md bg-slate-800/90 px-1.5 py-0.5 text-slate-400">
              {incident.service_name}
            </span>
            <span>{incident.environment}</span>
            <span className="text-slate-700">•</span>
            <span>{relativeTime(incident.last_seen_at)}</span>
            {incident.occurrence_count > 1 ? (
              <span className="ml-auto rounded-md bg-slate-800/90 px-1.5 py-0.5 text-slate-400">
                ×{incident.occurrence_count}
              </span>
            ) : null}
          </div>
          <div className="mt-2 flex items-center justify-between gap-2">
            <StatusBadge status={incident.status} pulse={active} />
            <span className="font-mono text-[10px] text-slate-600">
              {shortId(incident.incident_id, 10)}
            </span>
          </div>
        </div>
      </div>
    </button>
  );
}
