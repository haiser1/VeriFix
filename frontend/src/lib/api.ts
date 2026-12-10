import type {
  DemoScenario,
  DemoSimulationResponse,
  HitlDecisionResponse,
  Incident,
  IncidentListResponse,
  IncidentTraceResponse,
  RemediationRunListResponse,
  RemediationStartResponse,
} from "./types";

export const API_BASE = (
  process.env.NEXT_PUBLIC_VERIFIX_API_URL ?? "http://localhost:8000"
).replace(/\/$/, "");

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
    cache: "no-store",
  });

  if (!response.ok) {
    let detail = `Request failed with HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // Keep the HTTP fallback when the body is not JSON.
    }
    throw new ApiError(detail, response.status);
  }

  return (await response.json()) as T;
}

export const verifixApi = {
  listIncidents(limit = 100): Promise<IncidentListResponse> {
    return request(`/api/v1/incidents?limit=${limit}`);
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

  retryRemediation(incidentId: string): Promise<RemediationStartResponse> {
    return request(
      `/api/v1/incidents/${encodeURIComponent(incidentId)}/retry`,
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

  simulateDemo(scenario: DemoScenario): Promise<DemoSimulationResponse> {
    return request("/api/v1/demo/simulate", {
      method: "POST",
      body: JSON.stringify({ scenario, auto_start: true }),
    });
  },
};

export function traceStreamUrl(
  incidentId: string,
  runId: string,
  lastEventId?: string | null,
): string {
  const url = new URL(
    `${API_BASE}/api/v1/incidents/${encodeURIComponent(incidentId)}/stream`,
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
