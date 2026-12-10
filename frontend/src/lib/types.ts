export type IncidentStatus =
  | "triaging"
  | "reproducing"
  | "patching"
  | "verifying"
  | "awaiting_approval"
  | "resolved"
  | "escalated"
  | "failed"
  | "interrupted"
  | string;

export interface Incident {
  incident_id: string;
  fingerprint: string;
  source: string;
  service_name: string;
  environment: string;
  exception_type: string;
  error_summary: string;
  stack_trace: string;
  top_frames: Array<Record<string, unknown>>;
  trace_id: string | null;
  repo_url: string;
  base_commit: string;
  occurrence_count: number;
  status: IncidentStatus;
  failure_reason: string;
  last_run_id: string | null;
  created_at: string;
  updated_at: string;
  last_seen_at: string;
}

export interface IncidentListResponse {
  items: Incident[];
  total: number;
}

export interface RemediationRun {
  run_id: string;
  incident_id: string;
  thread_id: string;
  status: IncidentStatus;
  attempt_count: number;
  confidence_score: number;
  pr_url: string | null;
  branch_name: string | null;
  failure_reason: string;
  event_count: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export interface RemediationRunListResponse {
  items: RemediationRun[];
  total: number;
}

export interface TraceEvent {
  event_id: string;
  run_id: string;
  incident_id: string;
  node: string;
  event_type: string;
  message: string;
  attempt: number;
  duration_ms: number | null;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface IncidentTraceResponse {
  incident_id: string;
  run_id: string | null;
  events: TraceEvent[];
}

export interface RemediationStartResponse {
  incident_id: string;
  run_id: string | null;
  status: "queued";
  message: string;
}

export interface HitlDecisionResponse {
  incident_id: string;
  run_id: string;
  decision: "approved" | "rejected";
  status: IncidentStatus;
  pr_url: string | null;
  pr_closed: boolean;
  message: string;
}

export interface DemoSimulationResponse {
  incident_id: string;
  fingerprint: string;
  ingest_status: "accepted" | "duplicate";
  occurrence_count: number;
  run_id: string | null;
  status: "queued" | "ingested";
  message: string;
}

export type StreamState =
  | "idle"
  | "connecting"
  | "connected"
  | "reconnecting"
  | "done"
  | "error";

export type DemoScenario = "promo" | "fx" | "inventory";
