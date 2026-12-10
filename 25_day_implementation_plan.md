# IMPLEMENTATION_PLAN.md — 25-Day Build Roadmap (Dec 7 – Dec 31, 2026)

## Timeline Overview
- **Build Window:** December 7 – December 31, 2026 (25 Days)
- **Feature Freeze & E2E Working Build:** December 27, 2026 (Day 21)
- **Final Submission Deadline:** December 31, 2026 @ 22:15 WIB

---

## Phase 1: Foundation, Ingestion & Seeded Bug Service (Days 1–4 | Dec 7–10)
**Goal:** Establish infrastructure, observability webhook ingestion, deterministic guardrails, and a realistic target microservice for testing.

- [ ] **1.1 Monorepo & Infrastructure:** Initialize `backend/`, `frontend/`, `demo-target-service/`, and `docker-compose.yml` (FastAPI, PostgreSQL 16, Redis 7).
- [ ] **1.2 Seeded Target Microservice:** Build `demo-target-service` (FastAPI order & billing API) containing 3 realistic bugs:
  1. `KeyError` / `NoneType` dereference when optional promo payload is omitted.
  2. Type/precision mismatch on multi-currency discount calculation.
  3. Unhandled edge case on empty inventory array.
- [ ] **1.3 Incident Simulator Script:** Create a script in `demo-target-service` that triggers these endpoints and emits realistic Sentry-style & OpenTelemetry trace JSON payloads to the copilot webhook.
- [ ] **1.4 Pre-LLM Guardrails:** Implement `ingestion/scrubber.py` (secret/PII regex masking) and `ingestion/deduplicator.py` (Redis SHA-256 `SETNX` 15-minute window).
- [ ] **1.5 Webhook Endpoint:** Implement `POST /api/v1/webhooks/ingest` storing clean incident records in PostgreSQL.
- **Definition of Done (DoD):** Sending 10 identical error webhooks triggers only 1 database incident creation, with all secrets masked before storage.

---

## Phase 2: Ephemeral Docker Sandbox & Git Operations (Days 5–9 | Dec 11–15)
**Goal:** Build safe, isolated code execution and automated Git branch/PR workflows.

- [ ] **2.1 Docker Sandbox Runner:** Implement `sandbox/runner.py` using `docker-py` with `network_mode="none"`, `512MB` RAM cap, `1.0` CPU cap, `30s` hard timeout, and guaranteed container cleanup.
- [ ] **2.2 Static Diff Guardrails:** Implement `sandbox/diff_guard.py` enforcing `git apply --check`, `ast.parse` syntax verification, and max 5 modified files per patch.
- [ ] **2.3 Git & GitHub Tools:** Implement `tools/git_ops.py` (shallow clone at `base_commit`, `git log`, `git blame`, branch creation `fix/sre-copilot-*`) and `tools/github_pr.py` (automated PR creation with audit summary and draft-PR threshold logic).
- **Definition of Done (DoD):** Backend can clone the demo repo at a specific commit, run `pytest` inside a network-isolated container in under 5 seconds, apply a sample diff, and open a PR on GitHub.

---

## Phase 3: Cyclic Multi-Agent Engine (Days 10–16 | Dec 16–22)
**Goal:** Implement the core LangGraph state machine and 4 specialized agents (35% judging weight).

- [ ] **3.1 State & Checkpointer:** Define `IncidentState` in `orchestrator/state.py` and wire `AsyncPostgresSaver` in `orchestrator/checkpointer.py`.
- [ ] **3.2 Triage Agent:** Implement `agents/triage.py` with bounded tools (`fetch_otel_spans`, `fetch_surrounding_logs`, `read_code_slice`, `git_blame`, `search_symbol_refs`) outputting structured `RootCauseHypothesis`.
- [ ] **3.3 Reproducer Agent:** Implement `agents/reproducer.py` to generate a minimal failing `pytest` script and verify `repro_verified = True` inside the Docker sandbox.
- [ ] **3.4 Patch Architect & Verifier Loop:** Implement `agents/patcher.py` and `agents/verifier.py` with:
  - Bounded retry loop (`max_attempts = 3`).
  - Normalized `stderr` SHA-256 stagnation detector (early exit to `escalated` if identical error repeats).
  - Confidence scoring (`0.0 - 1.0`).
- [ ] **3.5 Live Event Pub/Sub:** Emit `TraceEvent` objects on every node transition, tool call, and retry.
- **Definition of Done (DoD):** End-to-end backend run detects a bug from `demo-target-service`, proves reproduction via failing test, self-heals a failed first patch attempt on retry #2, and opens a passing GitHub PR.

---

## Phase 4: Live Trace UI & HITL Dashboard (Days 17–21 | Dec 23–27)
**Goal:** Build a clear, interactive frontend showcasing live agent reasoning and human approval gates (15% judging weight).

**Phase 3 assets this phase builds on (do not rebuild):**
- `RemediationEvent` durable history plus Redis fan-out on `verifix:incident:<id>:events`.
- `GET /api/v1/incidents`, `GET /incidents/{id}`, `GET /incidents/{id}/runs`, and `GET /incidents/{id}/trace`.
- `POST /incidents/{id}/remediate` and `/retry`; persisted statuses include `awaiting_approval`, `resolved`, `escalated`, and `interrupted`.
- CORS support and a bare Next.js App Router scaffold.
- PRs are opened before the `awaiting_approval` pause; the UI must not imply automatic merging.

**Plan adjustments after Phase 3 implementation:**
- SSE is a transport over the existing event store and Redis channel, not a second event system.
- HITL records approval/rejection against the persisted run and appends an audit event; merging remains a GitHub action.
- Reuse existing incident/run fields. Add only the missing stream, decision, diff, and guarded demo-trigger APIs.
- Treat Redis as best-effort: the stream must replay from PostgreSQL and continue working when pub/sub is unavailable.

- [x] **4.1 SSE Stream Endpoint:** Add `GET /api/v1/incidents/{id}/stream?run_id=&last_event_id=`.
  - Select the requested run or the latest run, replay persisted events, honor `Last-Event-ID`/`last_event_id`, then consume live Redis messages.
  - De-duplicate replay and live events by `event_id`; emit `id`, `event: trace`, and JSON `data`.
  - Fall back to bounded DB polling when Redis is unavailable; send heartbeat comments and a terminal `event: done` summary before closing.
  - Tests cover replay, live delivery, reconnect cursor, missing incident/run, terminal close, and Redis-outage fallback.
- [x] **4.2 Incident Command Center:** Build the Next.js dashboard for active incidents, deduplication hit counts (`occurrence_count`), status badges, service/environment, last-seen time, and the latest run.
  - Add status filters for active, `awaiting_approval`, `escalated`, and `resolved`; preserve the selected incident in the URL.
  - Show loading, empty, API-error, and SSE-reconnect states without losing the trace history.
- [x] **4.3 Live Agent Graph (React Flow):** Install and disclose `@xyflow/react`.
  - Visualize `triage -> reproducer -> patcher -> verifier -> open_pr`, with an escalation branch and a visible verifier retry cycle.
  - Drive node state, attempt badges, and durations from existing `TraceEvent` fields (`node`, `event_type`, `attempt`, `duration_ms`); keep a trace timeline/terminal panel alongside the graph.
- [x] **4.4 Diff Inspector & HITL Gate:** Render the final unified patch diff and changed-file list for the selected run.
  - Expose the final `patch_diff`/`files_changed` through a durable trace event or a read-only run-summary endpoint; do not add a new artifact store.
  - Add `POST /api/v1/incidents/{id}/approve` and `/reject`, allowed only when the latest run is `awaiting_approval`; append a `hitl` audit event and update run/incident status atomically.
  - Approve marks the incident `resolved` and records the PR URL without merging. Reject marks it `escalated`, stores the reason, and closes the linked PR when credentials allow.
  - Add guarded `POST /api/v1/demo/simulate` support (disabled unless `ENABLE_DEMO_ENDPOINTS=true`) that reuses the existing simulator payload path, ingests through `process_ingest`, and enqueues remediation. The UI button returns the incident/run IDs and opens the stream.
- [x] **4.5 Frontend Quality & Demo Flow:** Add keyboard-accessible controls, responsive layouts, copyable incident/run IDs, PR links, and a compact judge walkthrough.
- **Definition of Done (DoD):** Clicking "Simulate Production Incident" creates one deduplicated incident, opens the trace stream, animates the cyclic agent path and retry, renders the final diff, PR link, and audit trail, and persists an approve or reject decision.

---

## Phase 5: Hardening, Public Deployment & Submission (Days 22–25 | Dec 28–31)
**Goal:** Production polish, fault-tolerance verification, live deployment, and Devpost submission.

- [ ] **5.1 Edge-Case & Fault-Tolerance Testing:** Verify graceful escalation for:
  - Unreproducible bugs (`needs_human_repro`).
  - Stagnant patches (2x identical `stderr` hash triggers early exit).
  - Simulated LLM rate-limit / timeout (exponential backoff recovery).
- [ ] **5.2 Public Cloud Deployment:** Deploy stack to a VPS/VM with Docker socket access; verify public HTTPS URL works cleanly for external judges.
- [ ] **5.3 Documentation & Disclosures:** Finalize `README.md` (architecture diagram, local & live judge testing instructions) and `DISCLOSURES.md` (all open-source packages, APIs, and LLMs).
- [ ] **5.4 Demo Video & Devpost Submission:** Record a tight 3–4 minute technical walkthrough showing architecture, guardrails, live bug simulation, self-healing retry, and PR creation. Submit at least 6 hours before the Dec 31 deadline.

---

## Starter Prompts for Your AI Coding Agent

### Prompt 1 — Scaffold & Target Microservice
> "Read `AGENTS.md` and `IMPLEMENTATION_PLAN.md`. Create the initial monorepo scaffold including `docker-compose.yml` (FastAPI, Postgres 16, Redis 7), `backend/app/config.py`, `DISCLOSURES.md`, and `demo-target-service/` (a FastAPI order & billing service with 3 seeded bugs, existing passing unit tests for normal flows, and a simulator script that emits Sentry + OpenTelemetry error webhook payloads)."

### Prompt 2 — Ingestion, Scrubber & Deduplicator
> "Read `AGENTS.md`. Implement `backend/app/ingestion/scrubber.py`, `deduplicator.py`, `parsers.py`, and `POST /api/v1/webhooks/ingest`. Enforce secret/PII redaction before persistence and Redis SHA-256 stack-trace deduplication (`SETNX`, 900s TTL). Include `pytest` unit tests covering both guardrails."

### Prompt 3 — Isolated Docker Sandbox & Diff Guard
> "Read `AGENTS.md`. Implement `backend/app/sandbox/runner.py` and `diff_guard.py` using `docker-py` with `network_mode='none'`, 512MB memory limit, 30s timeout, guaranteed container cleanup, `git apply --check`, and Python `ast.parse` validation. Add integration tests against `demo-target-service`."

### Prompt 4 — Cyclic LangGraph Orchestrator & Agents
> "Read `AGENTS.md`. Implement `backend/app/orchestrator/` (`state.py`, `graph.py`, `checkpointer.py`, `events.py`) and the 4 agents in `backend/app/agents/` (`triage.py`, `reproducer.py`, `patcher.py`, `verifier.py`) with bounded tools, max 3 retry attempts, and `stderr` SHA-256 stagnation detection."