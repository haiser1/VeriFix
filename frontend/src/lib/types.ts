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
  | "paused"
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
  pr_mode: PrMode;
  pr_title: string | null;
  pr_body: string | null;
  is_draft: boolean;
  showcase_pr_url: string | null;
  branch_name: string | null;
  failure_reason: string;
  event_count: number;
  queue_max_concurrent?: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

/** "real" is a GitHub pull request; "simulated" is a local demo preview. */
export type PrMode = "real" | "simulated";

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
  status: "queued" | "pausing" | "paused";
  message: string;
}

export interface HitlDecisionResponse {
  incident_id: string;
  run_id: string;
  decision: "approved" | "rejected";
  status: IncidentStatus;
  pr_url: string | null;
  pr_mode: PrMode;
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

export type IntegrationCategory =
  | "vcs"
  | "observability"
  | "llm"
  | "notifications";

export interface VcsIntegration {
  id: string;
  name: string;
  provider: string;
  api_url: string;
  token_hint: string | null;
  last_tested_at: string | null;
  last_test_status: string | null;
  created_at: string;
  updated_at: string;
}

export interface ObservabilityIntegration {
  id: string;
  name: string;
  provider: string;
  api_url: string | null;
  logs_url: string | null;
  org_slug: string | null;
  token_hint: string | null;
  has_webhook_secret: boolean;
  last_tested_at: string | null;
  last_test_status: string | null;
  created_at: string;
  updated_at: string;
}

export interface LlmIntegration {
  id: string;
  name: string;
  provider: string;
  base_url: string | null;
  fast_model: string;
  reasoning_model: string;
  api_key_hint: string | null;
  last_tested_at: string | null;
  last_test_status: string | null;
  created_at: string;
  updated_at: string;
}

export interface NotificationIntegration {
  id: string;
  name: string;
  provider: string;
  webhook_hint: string | null;
  last_tested_at: string | null;
  last_test_status: string | null;
  created_at: string;
}

export type IntegrationRecord =
  | VcsIntegration
  | ObservabilityIntegration
  | LlmIntegration
  | NotificationIntegration;

export interface IntegrationPayload {
  name?: string;
  provider?: string;
  api_url?: string | null;
  logs_url?: string | null;
  org_slug?: string | null;
  token?: string;
  api_token?: string;
  webhook_secret?: string;
  base_url?: string | null;
  fast_model?: string;
  reasoning_model?: string;
  api_key?: string;
  webhook_url?: string;
}

export interface IntegrationTestResponse {
  category: IntegrationCategory;
  integration_id: string;
  ok: boolean;
  status_code: number | null;
  message: string;
  last_tested_at: string | null;
  last_test_status: string | null;
}

export interface Project {
  id: string;
  name: string;
  repo_url: string | null;
  default_branch: string;
  service_name: string | null;
  observability_project_slug: string | null;
  vcs_integration_id: string | null;
  observability_integration_id: string | null;
  llm_integration_id: string | null;
  notification_integration_id: string | null;
  sandbox_profile_id: string | null;
  branch_prefix: string;
  confidence_threshold: number;
  test_command_override: string | null;
  auto_remediate: boolean;
  is_active: boolean;
  is_demo: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProjectPayload {
  name: string;
  repo_url: string | null;
  default_branch: string;
  service_name: string | null;
  observability_project_slug: string | null;
  vcs_integration_id: string | null;
  observability_integration_id: string | null;
  llm_integration_id: string | null;
  notification_integration_id: string | null;
  sandbox_profile_id: string | null;
  branch_prefix: string;
  confidence_threshold: number;
  test_command_override: string | null;
  auto_remediate: boolean;
  is_active: boolean;
}

export interface ProjectResolvedStatus {
  project_id: string;
  repo_url: string;
  service_name: string | null;
  default_branch: string;
  branch_prefix: string;
  confidence_threshold: number;
  sources: Record<string, "database" | "env" | "none">;
  vcs_configured: boolean;
  observability_configured: boolean;
  llm_configured: boolean;
  notification_configured: boolean;
  vcs_provider: string;
  observability_provider: string;
  llm_provider: string | null;
  llm_fast_model: string | null;
  llm_reasoning_model: string | null;
  notification_provider: string;
}

export type SandboxEcosystem = "python" | "node" | "go";
export type SandboxBuildStatus = "pending" | "building" | "ready" | "failed";

export interface SandboxProfile {
  id: string;
  name: string;
  ecosystem: SandboxEcosystem;
  base_image: string;
  system_packages: string[];
  language_packages: string[];
  default_test_command: string;
  memory_limit_mb: number;
  timeout_seconds: number;
  config_hash: string;
  cached_image_tag: string | null;
  build_status: SandboxBuildStatus;
  build_error: string | null;
  last_built_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface SandboxProfilePayload {
  name: string;
  ecosystem: SandboxEcosystem;
  base_image: string;
  system_packages: string[];
  language_packages: string[];
  default_test_command: string;
  memory_limit_mb: number;
  timeout_seconds: number;
}

export interface SandboxPreset {
  key: string;
  name: string;
  ecosystem: SandboxEcosystem;
  base_image: string;
  system_packages: string[];
  language_packages: string[];
  default_test_command: string;
  memory_limit_mb: number;
  timeout_seconds: number;
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  slug: string;
  plan_tier: string;
  role: string;
  is_demo: boolean;
}

export interface SessionUser {
  id: string;
  github_user_id: number;
  github_username: string;
  email: string | null;
  avatar_url: string | null;
  created_at: string;
  active_workspace_id: string | null;
  has_workspace: boolean;
  active_workspace: WorkspaceSummary | null;
  workspaces: WorkspaceSummary[];
  has_projects: boolean;
  notifications_enabled?: boolean;
}

export interface DemoWorkspaceResponse {
  workspace_id: string;
  project_id: string;
  is_demo: boolean;
  redirect_to: string;
}

export interface GitHubRepository {
  id: number;
  full_name: string;
  default_branch: string;
  private: boolean;
  html_url: string;
}

export interface SentryProject {
  id: string;
  slug: string;
  name: string;
  platform: string;
}
