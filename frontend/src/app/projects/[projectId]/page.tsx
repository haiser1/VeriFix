"use client";

import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Loader2,
  Settings,
  Sparkles,
  X,
} from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { AgentGraph } from "@/components/AgentGraph";
import { DemoControls } from "@/components/DemoControls";
import { DemoWalkthrough } from "@/components/DemoWalkthrough";
import { DiffViewer } from "@/components/DiffViewer";
import { HitlPanel } from "@/components/HitlPanel";
import { IncidentHeader } from "@/components/IncidentHeader";
import { VeriFixMark } from "@/components/VeriFixMark";
import { IncidentList } from "@/components/IncidentList";
import { PullRequestPanel } from "@/components/PullRequestPanel";
import { SummaryPanel } from "@/components/SummaryPanel";
import { ProjectSwitcher } from "@/components/ProjectSwitcher";
import { TraceConsole } from "@/components/TraceConsole";
import { DemoModeBadge } from "@/components/DemoModeBadge";
import { useIncidentStream } from "@/hooks/useIncidentStream";
import { ApiError, verifixApi } from "@/lib/api";
import type {
  DemoScenario,
  Incident,
  Project,
  RemediationRun,
  TraceEvent,
} from "@/lib/types";

function messageFromError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Unexpected request failure";
}

function mergeTrace(incoming: TraceEvent[], current: TraceEvent[]): TraceEvent[] {
  const incomingIds = new Set(incoming.map((event) => event.event_id));
  return [...incoming, ...current.filter((event) => !incomingIds.has(event.event_id))];
}

export default function ProjectCommandCenterPage() {
  const params = useParams<{ projectId: string }>();
  const projectId = params.projectId;
  const [project, setProject] = useState<Project | null>(null);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [total, setTotal] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [incident, setIncident] = useState<Incident | null>(null);
  const [runs, setRuns] = useState<RemediationRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [trace, setTrace] = useState<TraceEvent[]>([]);
  const [traceCursor, setTraceCursor] = useState<string | null>(null);
  const [traceReady, setTraceReady] = useState(false);
  const [streamEpoch, setStreamEpoch] = useState(0);
  const [detailReady, setDetailReady] = useState(false);
  const [loadingIncidents, setLoadingIncidents] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [demoBusy, setDemoBusy] = useState<DemoScenario | null>(null);
  const [autoFollow, setAutoFollow] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const detailRequest = useRef(0);
  const traceSyncRequest = useRef(0);
  const selectedIdRef = useRef(selectedId);
  const selectedRunIdRef = useRef(selectedRunId);

  useEffect(() => {
    let cancelled = false;
    setProject(null);
    verifixApi
      .getProject(projectId)
      .then((value) => {
        if (!cancelled) setProject(value);
      })
      .catch((requestError) => {
        if (!cancelled) setError(messageFromError(requestError));
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  useEffect(() => {
    selectedIdRef.current = selectedId;
  }, [selectedId]);

  useEffect(() => {
    selectedRunIdRef.current = selectedRunId;
  }, [selectedRunId]);

  const selectedRun = useMemo(() => {
    if (selectedRunId) {
      return runs.find((run) => run.run_id === selectedRunId) ?? null;
    }
    return runs[0] ?? null;
  }, [runs, selectedRunId]);

  const graphStatus = selectedRun?.status ?? incident?.status ?? null;

  // The seeded scenario injector belongs to demo projects only, so a real
  // repo-connected project keeps its production incident history clean.
  const showDemoControls = project?.is_demo === true;

  const loadIncidents = useCallback(async (silent = false) => {
    if (!silent) setLoadingIncidents(true);
    try {
      const data = await verifixApi.listIncidents(projectId);
      setIncidents(data.items);
      setTotal(data.total);
      setSelectedId((current) => {
        if (current && data.items.some((item) => item.incident_id === current)) {
          return current;
        }
        return data.items[0]?.incident_id ?? null;
      });
      if (!silent) setError(null);
    } catch (requestError) {
      if (!silent) setError(messageFromError(requestError));
    } finally {
      if (!silent) setLoadingIncidents(false);
    }
  }, [projectId]);

  const refreshDetail = useCallback(
    async (silent = false) => {
      if (!selectedId) return;
      const requestId = ++detailRequest.current;
      if (!silent) setLoadingDetail(true);
      try {
        const [detail, runList] = await Promise.all([
          verifixApi.getIncident(selectedId),
          verifixApi.listRuns(selectedId),
        ]);
        if (detailRequest.current !== requestId) return;
        setIncident(detail);
        setRuns(runList.items);
        setSelectedRunId((current) => {
          if (current && runList.items.some((run) => run.run_id === current)) {
            return current;
          }
          return runList.items[0]?.run_id ?? null;
        });
        setDetailReady(true);
        if (!silent) setError(null);
      } catch (requestError) {
        if (detailRequest.current !== requestId) return;
        if (!silent) {
          setError(messageFromError(requestError));
          setDetailReady(true);
        }
      } finally {
        if (detailRequest.current === requestId && !silent) setLoadingDetail(false);
      }
    },
    [selectedId],
  );

  useEffect(() => {
    const requested = new URL(window.location.href).searchParams.get(
      "incident",
    );
    if (requested) {
      setSelectedId(requested);
    }
  }, [projectId]);

  useEffect(() => {
    if (!selectedId) return;
    const url = new URL(window.location.href);
    if (url.searchParams.get("incident") === selectedId) return;
    url.searchParams.set("incident", selectedId);
    window.history.replaceState(null, "", url);
  }, [selectedId]);

  useEffect(() => {
    void loadIncidents();
    const timer = window.setInterval(() => {
      void loadIncidents(true);
    }, 15_000);
    return () => window.clearInterval(timer);
  }, [loadIncidents]);

  useEffect(() => {
    setDetailReady(false);
  }, [selectedId]);

  useEffect(() => {
    void refreshDetail();
    const timer = window.setInterval(() => {
      void refreshDetail(true);
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [refreshDetail]);

  useEffect(() => {
    const requestId = ++traceSyncRequest.current;
    setTrace([]);
    setTraceCursor(null);
    setTraceReady(false);
    if (!selectedId || !selectedRunId) return;
    let cancelled = false;
    verifixApi
      .getTrace(selectedId, selectedRunId)
      .then((response) => {
        if (cancelled || traceSyncRequest.current !== requestId) return;
        setTrace(response.events);
        setTraceCursor(response.events.at(-1)?.event_id ?? null);
        setTraceReady(true);
      })
      .catch((requestError) => {
        if (cancelled || traceSyncRequest.current !== requestId) return;
        setError(messageFromError(requestError));
        setTraceReady(true);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, selectedRunId]);

  const syncTrace = useCallback(async () => {
    if (!selectedId || !selectedRunId) return;
    const incidentId = selectedId;
    const runId = selectedRunId;
    const requestId = ++traceSyncRequest.current;
    try {
      const response = await verifixApi.getTrace(incidentId, runId);
      if (
        traceSyncRequest.current !== requestId ||
        selectedIdRef.current !== incidentId ||
        selectedRunIdRef.current !== runId
      ) {
        return;
      }
      setTrace((current) => mergeTrace(response.events, current));
    } catch (requestError) {
      if (traceSyncRequest.current !== requestId) return;
      setError(messageFromError(requestError));
    }
  }, [selectedId, selectedRunId]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 7000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const handleStreamEvent = useCallback((event: TraceEvent) => {
    setTrace((current) => {
      if (current.some((item) => item.event_id === event.event_id)) {
        return current;
      }
      return [...current, event];
    });
  }, []);

  const handleStreamStatus = useCallback((run: RemediationRun) => {
    if (run.incident_id !== selectedIdRef.current) return;
    setRuns((current) => {
      const index = current.findIndex((item) => item.run_id === run.run_id);
      if (index === -1) return [run, ...current];
      const next = [...current];
      next[index] = run;
      return next;
    });
    setIncident((current) =>
      current && current.incident_id === run.incident_id
        ? { ...current, status: run.status }
        : current,
    );
    setIncidents((current) =>
      current.map((item) =>
        item.incident_id === run.incident_id
          ? { ...item, status: run.status }
          : item,
      ),
    );
  }, []);

  const streamState = useIncidentStream({
    incidentId: selectedId,
    runId: selectedRunId,
    enabled: traceReady && selectedRunId !== null,
    lastEventId: traceCursor,
    restartKey: streamEpoch,
    onEvent: handleStreamEvent,
    onStatus: handleStreamStatus,
    onDone: () => {
      void refreshDetail(true);
      void syncTrace();
    },
  });

  const handleStart = async (retryMode?: "failed" | "full") => {
    if (!selectedId) return;
    setBusy(retryMode ? `retry-${retryMode}` : "start");
    setError(null);
    try {
      const response = retryMode
        ? await verifixApi.retryRemediation(selectedId, retryMode)
        : await verifixApi.startRemediation(selectedId);
      if (selectedIdRef.current !== selectedId) return;
      if (response.run_id) {
        setSelectedRunId(response.run_id);
      }
      if (retryMode === "failed") {
        setStreamEpoch((current) => current + 1);
      }
      setIncident((current) =>
        current ? { ...current, status: "queued" } : current,
      );
      setNotice(response.message);
      await refreshDetail(true);
      await loadIncidents(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const handleStop = async () => {
    if (!selectedId) return;
    setBusy("stop");
    setError(null);
    try {
      const response = await verifixApi.stopRemediation(
        selectedId,
        selectedRun?.run_id,
      );
      if (selectedIdRef.current !== selectedId) return;
      setNotice(response.message);
      if (response.status === "paused") {
        setIncident((current) =>
          current ? { ...current, status: "paused" } : current,
        );
        setRuns((current) =>
          current.map((run) =>
            run.run_id === response.run_id ? { ...run, status: "paused" } : run,
          ),
        );
      }
      await refreshDetail(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const handleResume = async () => {
    if (!selectedId) return;
    setBusy("resume");
    setError(null);
    try {
      const response = await verifixApi.resumeRemediation(selectedId);
      if (selectedIdRef.current !== selectedId) return;
      if (response.run_id) {
        setSelectedRunId(response.run_id);
      }
      setStreamEpoch((current) => current + 1);
      setIncident((current) =>
        current ? { ...current, status: "queued" } : current,
      );
      setNotice(response.message);
      await refreshDetail(true);
      await loadIncidents(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const handleDecision = async (
    decision: "approve" | "reject",
    reason: string,
  ) => {
    if (!selectedId || !selectedRun) return;
    setBusy(decision);
    setError(null);
    try {
      const response = await verifixApi.decide(selectedId, decision, {
        run_id: selectedRun.run_id,
        reason,
      });
      if (selectedIdRef.current !== selectedId) return;
      setNotice(response.message);
      setIncident((current) =>
        current ? { ...current, status: response.status } : current,
      );
      setRuns((current) =>
        current.map((run) =>
          run.run_id === response.run_id
            ? { ...run, status: response.status, pr_url: response.pr_url }
            : run,
        ),
      );
      await refreshDetail(true);
      void syncTrace();
      await loadIncidents(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setBusy(null);
    }
  };

  const handleDemo = async (scenario: DemoScenario) => {
    setDemoBusy(scenario);
    setError(null);
    try {
      const response = await verifixApi.simulateDemo(scenario, projectId);
      const sameIncident = selectedIdRef.current === response.incident_id;
      setNotice(response.message);
      setSelectedId(response.incident_id);
      if (response.run_id) {
        setSelectedRunId(response.run_id);
      }
      if (sameIncident) {
        await refreshDetail(true);
      }
      await loadIncidents(true);
    } catch (requestError) {
      setError(messageFromError(requestError));
    } finally {
      setDemoBusy(null);
    }
  };

  const selectIncident = (incidentId: string) => {
    if (incidentId === selectedId) return;
    setSelectedId(incidentId);
    setSelectedRunId(null);
    setIncident(null);
    setRuns([]);
    setTrace([]);
    setTraceCursor(null);
    setTraceReady(false);
    setDetailReady(false);
    setLoadingDetail(true);
  };

  const selectRun = (runId: string) => {
    if (runId === selectedRunId) return;
    setSelectedRunId(runId);
    setTrace([]);
    setTraceCursor(null);
    setTraceReady(false);
  };

  return (
    <div className="min-h-screen bg-[#060a11]">
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-[#060a11]/90 backdrop-blur-xl">
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Link
            href="/projects"
            aria-label="VeriFix projects overview"
            className="flex items-center gap-3 transition hover:opacity-90"
          >
            <span className="relative inline-flex h-10 w-10 items-center justify-center rounded-xl border border-cyan-400/30 bg-gradient-to-br from-cyan-400/20 to-emerald-400/5 text-cyan-100">
              <VeriFixMark className="h-7 w-7" />
              <span className="absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full bg-emerald-400 shadow-[0_0_10px_rgba(52,211,153,0.8)]" />
            </span>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-semibold tracking-tight text-slate-100">
                  VeriFix
                </h1>
                <span className="rounded-full border border-slate-800 bg-slate-900 px-2 py-0.5 text-[10px] uppercase tracking-[0.16em] text-slate-500">
                  Project command center
                </span>
              </div>
              <p className="text-xs text-slate-500">
                {project
                  ? `${project.name} · ${project.repo_url ?? "No repository linked"}`
                  : "Self-healing incident triage with verified patches and human approval."}
              </p>
            </div>
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            {project?.is_demo ? <DemoModeBadge /> : null}
            <span className="hidden items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[10px] uppercase tracking-wider text-slate-500 sm:inline-flex">
              <Activity className="h-3 w-3 text-emerald-400" />
              {incidents.length} in queue
            </span>
            <ProjectSwitcher currentProjectId={projectId} />
            <Link
              href="/manage"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-[11px] text-slate-400 transition hover:border-cyan-500/40 hover:text-cyan-200"
            >
              <Settings className="h-3 w-3" />
              Manage
            </Link>
            {showDemoControls ? (
              <DemoControls busyScenario={demoBusy} onSimulate={handleDemo} />
            ) : null}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] px-4 pt-4 sm:px-6">
        <DemoWalkthrough />
      </main>

      <main className="mx-auto grid max-w-[1600px] gap-5 px-4 py-5 sm:px-6 lg:grid-cols-[320px_minmax(0,1fr)]">
        <div className="flex min-h-0 lg:sticky lg:top-[84px] lg:h-[calc(100vh-105px)]">
          <IncidentList
            incidents={incidents}
            total={total}
            selectedId={selectedId}
            loading={loadingIncidents}
            onSelect={selectIncident}
          />
        </div>

        <div className="min-w-0 space-y-5 lg:sticky lg:top-[84px] lg:h-[calc(100vh-105px)] lg:overflow-y-auto lg:overscroll-contain lg:pr-1 [scrollbar-color:rgb(51_65_85)_transparent] [scrollbar-width:thin]">
          {error ? (
            <Banner
              tone="error"
              icon={<AlertCircle className="h-4 w-4" />}
              message={error}
              onDismiss={() => setError(null)}
            />
          ) : null}
          {notice ? (
            <Banner
              tone="success"
              icon={<CheckCircle2 className="h-4 w-4" />}
              message={notice}
              onDismiss={() => setNotice(null)}
            />
          ) : null}

          {!incident &&
          (loadingDetail || (selectedId !== null && !detailReady)) ? (
            <div className="flex min-h-[520px] items-center justify-center rounded-2xl border border-slate-800/80 bg-slate-950/50">
              <div className="flex items-center gap-3 text-sm text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin text-cyan-300" />
                Loading incident command center…
              </div>
            </div>
          ) : !incident ? (
            <EmptyState
              demoBusy={demoBusy}
              showDemoControls={showDemoControls}
              onDemo={handleDemo}
              onRefresh={() => void loadIncidents()}
            />
          ) : (
            <>
              <IncidentHeader
                incident={incident}
                runs={runs}
                selectedRun={selectedRun}
                onRunChange={selectRun}
                onStart={() => void handleStart()}
                onRetry={(mode) => void handleStart(mode)}
                onStop={() => void handleStop()}
                onResume={() => void handleResume()}
                onRefresh={() => {
                  void refreshDetail();
                  void syncTrace();
                  void loadIncidents(true);
                }}
                busy={busy !== null || demoBusy !== null}
                streamState={streamState}
                detailReady={detailReady}
              />

              <AgentGraph run={selectedRun} status={graphStatus} events={trace} />

              <div className="grid min-h-0 gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]">
                <TraceConsole
                  events={trace}
                  streamState={streamState}
                  autoFollow={autoFollow}
                  onToggleAutoFollow={() => setAutoFollow((value) => !value)}
                />
                <div className="space-y-5">
                  <SummaryPanel
                    incident={incident}
                    run={selectedRun}
                    events={trace}
                  />
                  <HitlPanel
                    incident={incident}
                    run={selectedRun}
                    busy={busy !== null}
                    onDecision={(decision, reason) =>
                      void handleDecision(decision, reason)
                    }
                  />
                  <PullRequestPanel
                    run={selectedRun}
                    diffAvailable={trace.some(
                      (event) =>
                        typeof event.data.patch_diff === "string" &&
                        event.data.patch_diff.trim().length > 0,
                    )}
                  />
                  <DiffViewer events={trace} run={selectedRun} />
                </div>
              </div>
            </>
          )}
        </div>
      </main>
    </div>
  );
}

function Banner({
  tone,
  icon,
  message,
  onDismiss,
}: {
  tone: "error" | "success";
  icon: ReactNode;
  message: string;
  onDismiss: () => void;
}) {
  const classes =
    tone === "error"
      ? "border-rose-500/30 bg-rose-500/[0.08] text-rose-200"
      : "border-emerald-500/30 bg-emerald-500/[0.08] text-emerald-200";
  return (
    <div
      className={`flex items-start gap-2.5 rounded-xl border px-4 py-3 text-xs leading-5 ${classes}`}
      role="status"
    >
      <span className="mt-0.5 shrink-0">{icon}</span>
      <p className="min-w-0 flex-1">{message}</p>
      <button
        type="button"
        onClick={onDismiss}
        className="shrink-0 rounded-md p-0.5 opacity-60 transition hover:opacity-100"
        aria-label="Dismiss"
      >
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

function EmptyState({
  demoBusy,
  showDemoControls,
  onDemo,
  onRefresh,
}: {
  demoBusy: DemoScenario | null;
  showDemoControls: boolean;
  onDemo: (scenario: DemoScenario) => void;
  onRefresh: () => void;
}) {
  return (
    <div className="flex min-h-[560px] flex-col items-center justify-center rounded-2xl border border-slate-800/80 bg-slate-950/50 p-8 text-center">
      <span className="inline-flex h-14 w-14 items-center justify-center rounded-2xl border border-cyan-400/20 bg-cyan-400/[0.07] text-cyan-300">
        <Sparkles className="h-6 w-6" />
      </span>
      <h2 className="mt-4 text-xl font-semibold text-slate-100">
        No incidents in this project
      </h2>
      <p className="mt-2 max-w-md text-sm leading-6 text-slate-500">
        {showDemoControls
          ? "Inject one of the seeded orders-api failures to watch ingestion, triage, reproduction, patching, verification, and the human approval gate in real time."
          : "Incidents arrive from the connected observability integration. Seeded demo scenarios are only available in the Demo Workspace."}
      </p>
      {showDemoControls ? (
        <div className="mt-5">
          <DemoControls busyScenario={demoBusy} onSimulate={onDemo} />
        </div>
      ) : null}
      <button
        type="button"
        onClick={onRefresh}
        className="mt-4 text-xs text-slate-500 transition hover:text-slate-300"
      >
        Refresh incident queue
      </button>
    </div>
  );
}
