import type {
  DemoScenario,
  DemoSimulationResponse,
  DemoWorkspaceResponse,
  GitHubRepository,
  HitlDecisionResponse,
  Incident,
  IncidentListResponse,
  IncidentTraceResponse,
  IntegrationCategory,
  IntegrationPayload,
  IntegrationRecord,
  IntegrationTestResponse,
  Project,
  ProjectPayload,
  ProjectResolvedStatus,
  RemediationRunListResponse,
  RemediationStartResponse,
  SandboxPreset,
  SandboxProfile,
  SandboxProfilePayload,
  SentryProject,
  SessionUser,
  WorkspaceSummary,
} from "./types";

export const API_BASE = (
  process.env.VERIFIX_API_URL ||
  (process.env.NODE_ENV === "development" ? "http://localhost:8000" : "")
).replace(/\/$/, "");

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * The session lives in the HttpOnly `verifix_session` cookie. The signed token
 * carries the user and the active workspace, so no credential header and no
 * `X-Workspace-ID` header are sent from the browser.
 */
function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  if (window.location.pathname.startsWith("/login")) return;
  const next = `${window.location.pathname}${window.location.search}`;
  window.location.assign(`/login?next=${encodeURIComponent(next)}`);
}

async function request<T>(
  path: string,
  init?: RequestInit,
  options?: { redirectOnUnauthorized?: boolean },
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
    credentials: "include",
    cache: "no-store",
  });

  if (!response.ok) {
    let detail = `Request failed with HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        detail = body.detail;
      } else if (Array.isArray(body.detail)) {
        detail = body.detail
          .map((entry) => {
            if (typeof entry === "string") return entry;
            if (entry && typeof entry === "object" && "msg" in entry) {
              return String((entry as { msg: unknown }).msg);
            }
            return JSON.stringify(entry);
          })
          .join("; ");
      }
    } catch {
      // Keep the HTTP fallback when the body is not JSON.
    }
    if (response.status === 401 && options?.redirectOnUnauthorized !== false) {
      redirectToLogin();
    }
    throw new ApiError(detail, response.status);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export const verifixApi = {
  me(): Promise<SessionUser> {
    // Single-tenant installs return 401 here; callers handle that silently.
    return request("/api/v1/auth/me", undefined, {
      redirectOnUnauthorized: false,
    });
  },

  logout(): Promise<{ status: string }> {
    return request("/api/v1/auth/logout", { method: "POST" });
  },

  activateWorkspace(workspaceId: string): Promise<{ status: string }> {
    return request(
      `/api/v1/auth/workspaces/${encodeURIComponent(workspaceId)}/activate`,
      { method: "POST" },
    );
  },

  createWorkspace(name: string): Promise<WorkspaceSummary> {
    return request("/api/v1/auth/workspaces", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
  },

  /** Idempotent: creates (or reuses) the demo workspace and activates it. */
  createDemoWorkspace(): Promise<DemoWorkspaceResponse> {
    return request("/api/v1/workspaces/demo", { method: "POST" });
  },

  githubInstallUrl(returnTo?: string): Promise<{ install_url: string }> {
    const query = returnTo
      ? `?return_to=${encodeURIComponent(returnTo)}`
      : "";
    return request(`/api/v1/integrations/github/install-url${query}`);
  },

  sentryInstallUrl(returnTo?: string): Promise<{ install_url: string }> {
    const query = returnTo
      ? `?return_to=${encodeURIComponent(returnTo)}`
      : "";
    return request(`/api/v1/integrations/sentry/install-url${query}`);
  },

  githubRepositories(integrationId: string): Promise<GitHubRepository[]> {
    return request(
      `/api/v1/integrations/github/${encodeURIComponent(integrationId)}/repositories`,
    );
  },

  sentryProjects(integrationId: string): Promise<SentryProject[]> {
    return request(
      `/api/v1/integrations/sentry/${encodeURIComponent(integrationId)}/projects`,
    );
  },

  listIncidents(projectId: string, limit = 100): Promise<IncidentListResponse> {
    const query = new URLSearchParams({
      project_id: projectId,
      limit: String(limit),
    });
    return request(`/api/v1/incidents?${query.toString()}`);
  },

  getIncident(incidentId: string): Promise<Incident> {
    return request(`/api/v1/incidents/${encodeURIComponent(incidentId)}`);
  },

  listRuns(incidentId: string): Promise<RemediationRunListResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/runs`,
    );
  },

  getTrace(incidentId: string, runId?: string | null): Promise<IncidentTraceResponse> {
    const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/trace${query}`,
    );
  },

  startRemediation(incidentId: string): Promise<RemediationStartResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/remediate`,
      { method: "POST" },
    );
  },

  retryRemediation(
    incidentId: string,
    mode: "failed" | "full" = "failed",
  ): Promise<RemediationStartResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/retry?mode=${mode}`,
      { method: "POST" },
    );
  },

  stopRemediation(
    incidentId: string,
    runId?: string | null,
  ): Promise<RemediationStartResponse> {
    const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/stop${query}`,
      { method: "POST" },
    );
  },

  resumeRemediation(incidentId: string): Promise<RemediationStartResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/resume`,
      { method: "POST" },
    );
  },

  decide(
    incidentId: string,
    decision: "approve" | "reject",
    body: { run_id?: string; reason?: string },
  ): Promise<HitlDecisionResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/${decision}`,
      { method: "POST", body: JSON.stringify(body) },
    );
  },

  simulateDemo(
    scenario: DemoScenario,
    projectId: string,
  ): Promise<DemoSimulationResponse> {
    return request("/api/v1/demo/simulate", {
      method: "POST",
      body: JSON.stringify({
        scenario,
        project_id: projectId,
        auto_start: true,
      }),
    });
  },

  listIntegrations(category: IntegrationCategory): Promise<IntegrationRecord[]> {
    return request(`/api/v1/integrations/${category}`);
  },

  createIntegration(
    category: IntegrationCategory,
    payload: IntegrationPayload,
  ): Promise<IntegrationRecord> {
    return request(`/api/v1/integrations/${category}`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateIntegration(
    category: IntegrationCategory,
    integrationId: string,
    payload: IntegrationPayload,
  ): Promise<IntegrationRecord> {
    return request(
      `/api/v1/integrations/${category}/${encodeURIComponent(integrationId)}`,
      { method: "PUT", body: JSON.stringify(payload) },
    );
  },

  deleteIntegration(
    category: IntegrationCategory,
    integrationId: string,
  ): Promise<void> {
    return request(
      `/api/v1/integrations/${category}/${encodeURIComponent(integrationId)}`,
      { method: "DELETE" },
    );
  },

  testIntegration(
    category: IntegrationCategory,
    integrationId: string,
  ): Promise<IntegrationTestResponse> {
    return request(
      `/api/v1/integrations/${category}/${encodeURIComponent(integrationId)}/test`,
      { method: "POST" },
    );
  },

  listProjects(): Promise<Project[]> {
    return request("/api/v1/projects");
  },

  getProject(projectId: string): Promise<Project> {
    return request(`/api/v1/projects/${encodeURIComponent(projectId)}`);
  },

  createProject(payload: ProjectPayload): Promise<Project> {
    return request("/api/v1/projects", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateProject(projectId: string, payload: ProjectPayload): Promise<Project> {
    return request(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  deleteProject(projectId: string): Promise<void> {
    return request(`/api/v1/projects/${encodeURIComponent(projectId)}`, {
      method: "DELETE",
    });
  },

  getProjectResolvedStatus(projectId: string): Promise<ProjectResolvedStatus> {
    return request(
      `/api/v1/projects/${encodeURIComponent(projectId)}/resolved-status`,
    );
  },

  listSandboxProfiles(): Promise<SandboxProfile[]> {
    return request("/api/v1/sandboxes");
  },

  listSandboxPresets(): Promise<SandboxPreset[]> {
    return request("/api/v1/sandboxes/presets");
  },

  createSandboxProfile(
    payload: SandboxProfilePayload,
  ): Promise<SandboxProfile> {
    return request("/api/v1/sandboxes", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateSandboxProfile(
    profileId: string,
    payload: SandboxProfilePayload,
  ): Promise<SandboxProfile> {
    return request(`/api/v1/sandboxes/${encodeURIComponent(profileId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  deleteSandboxProfile(profileId: string): Promise<void> {
    return request(`/api/v1/sandboxes/${encodeURIComponent(profileId)}`, {
      method: "DELETE",
    });
  },

  buildSandboxProfile(profileId: string, force = false): Promise<SandboxProfile> {
    return request(
      `/api/v1/sandboxes/${encodeURIComponent(profileId)}/build${
        force ? "?force=true" : ""
      }`,
      { method: "POST" },
    );
  },
};

export function traceStreamUrl(
  incidentId: string,
  runId: string,
  lastEventId?: string | null,
): string {
  const url = new URL(
    `${API_BASE}/api/v1/incidents/${encodeURIComponent(incidentId)}/stream`,
    typeof window !== "undefined"
      ? window.location.origin
      : "http://localhost:3000",
  );
  url.searchParams.set("run_id", runId);
  if (lastEventId) {
    url.searchParams.set("last_event_id", lastEventId);
  }
  return url.toString();
}

export function incidentUrl(incident: Incident): string {
  return `${API_BASE}/api/v1/incidents/${encodeURIComponent(incident.incident_id)}`;
}
