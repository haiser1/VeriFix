# AGENTS.md — Self-Healing SRE & Incident Triage Copilot

## 1. Project Identity & Hackathon Context
- **Target Event:** Zyrelyx Global AI Hackathon (Submission Deadline: Dec 31, 2026 @ 22:15 WIB / 20:45 IST).
- **Primary Judging Weights:**
  - **Technical Architecture & Engineering Depth (35%):** Stateful multi-agent cyclic orchestration, deterministic tool guardrails, fault tolerance, state persistence, and clean modular code. Zero thin prompt wrappers.
  - **Innovation & Originality (25%):** Hypothesis-driven bug reproduction in isolated sandboxes before patch generation.
  - **Real-World Utility & Scalability (25%):** Secret redaction, deduplication, rate-limit resilience, and Human-in-the-Loop (HITL) PR gates.
  - **Execution & Demo Clarity (15%):** Live deployed web app, real-time agent trace visualization, and end-to-end reproducible demo.
- **Compliance Rule (Original Build & Disclosure):** All core orchestration, prompts, and UI must be written fresh during Dec 2026. Every third-party library, SDK, API, and foundation model must be explicitly logged in `DISCLOSURES.md` and `README.md`.

## 2. Current Scope Boundary (MVP vs. Deferred)
- **IN SCOPE (MVP):**
  1. Webhook ingestion from Observability / Error Trackers (Sentry-compatible JSON payload & OpenTelemetry trace/span webhook).
  2. Pull-based enrichment tools (`fetch_otel_spans`, `fetch_surrounding_logs`) querying observability APIs by `trace_id`.
  3. Cyclic LangGraph multi-agent workflow: `Triage -> Reproducer -> Patcher -> Verifier -> PR/Escalation`.
  4. Ephemeral Docker Sandbox execution with strict network/resource isolation.
  5. Real-time Server-Sent Events (SSE) trace viewer + HITL approval dashboard.
- **OUT OF SCOPE (Deferred / Post-MVP):**
  - Standalone server log-shipper daemon for raw `stdout`/file tailing (keep documentation reference only; do not spend MVP sprint time building it).

## 3. Tech Stack & Directory Structure
- **Backend:** Python 3.12, FastAPI, LangGraph, PydanticAI / Pydantic v2, SQLAlchemy (async), PostgreSQL (state & LangGraph checkpointer), Redis (incident deduplication & rate-limit state), Docker SDK (`docker-py`), `httpx` (with `tenacity` retries).
- **Frontend:** Next.js (App Router, TypeScript), Tailwind CSS, React Flow (`@xyflow/react`) for live node graph, EventSource (SSE) for real-time trace & terminal logs.
- **Repository Layout:**
  ```text
  self-healing-sre-copilot/
  ├── AGENTS.md
  ├── IMPLEMENTATION_PLAN.md
  ├── DISCLOSURES.md
  ├── docker-compose.yml
  ├── backend/
  │   ├── app/
  │   │   ├── main.py              # FastAPI app, lifespan, SSE trace endpoint
  │   │   ├── config.py            # Typed settings (Pydantic BaseSettings)
  │   │   ├── api/                 # webhooks.py, incidents.py, stream.py
  │   │   ├── ingestion/           # scrubber.py, deduplicator.py, parsers.py
  │   │   ├── orchestrator/        # state.py, graph.py, checkpointer.py, events.py
  │   │   ├── agents/              # triage.py, reproducer.py, patcher.py, verifier.py
  │   │   ├── sandbox/             # runner.py, diff_guard.py
  │   │   └── tools/               # observability.py, git_ops.py, github_pr.py
  │   └── tests/
  ├── frontend/
  │   └── src/
  └── demo-target-service/         # Seeded buggy FastAPI microservice + mock OTel/Sentry emitter
  ```

## 4. Core State Contract (`IncidentState`)
All LangGraph nodes MUST read and return partial updates conforming to this typed contract:
- `incident_id: str`
- `fingerprint: str`
- `repo_url: str`
- `base_commit: str`
- `trace_id: str | None`
- `error_summary: str`
- `suspected_files: list[str]`
- `root_cause_hypothesis: dict`
- `repro_script_path: str | None`
- `repro_code: str | None`
- `repro_verified: bool`
- `patch_diff: str | None`
- `attempt_count: int`
- `max_attempts: int` (default `3`)
- `last_stderr: str`
- `last_error_hash: str`
- `test_passed: bool`
- `confidence_score: float`
- `pr_url: str | None`
- `status: Literal["triaging", "reproducing", "patching", "verifying", "awaiting_approval", "resolved", "escalated"]`
- `trace_events: Annotated[list[TraceEvent], operator.add]`

## 5. Non-Negotiable Engineering Guardrails
1. **Sandbox Isolation:** Every Docker sandbox container MUST run with `network_mode="none"`, `mem_limit="512m"`, `nano_cpus=1_000_000_000`, `read_only=False` (ephemeral tmpfs/workdir only), and a hard execution timeout of `30` seconds. Always `remove(force=True)` in a `finally` block.
2. **Pre-LLM Scrubbing:** Pass all incoming webhook payloads and pulled logs through `ingestion/scrubber.py` (masking JWTs, Bearer tokens, API keys, passwords, emails) BEFORE persisting or sending to any LLM.
3. **Deduplication Gate:** Compute SHA-256 of `exception_type + top_3_in_app_frames`. Lock in Redis (`SETNX`, TTL `900s`). Duplicate events append to incident occurrence count without spawning a new graph run.
4. **Loop & Stagnation Termination:**
   - Stop immediately if `attempt_count >= max_attempts` (`3`).
   - Compute SHA-256 of normalized `stderr` after each failed verification. If `new_error_hash == last_error_hash`, abort retry loop immediately (`status = "escalated"`) to prevent token burn.
5. **Diff Safety & PR Policy:**
   - Validate all generated patches with `git apply --check` and Python `ast.parse` before running tests.
   - Reject patches modifying more than `5` files.
   - Never push to `main`/`master`. Always create branch `fix/sre-copilot-{incident_id[:8]}`. Open as Draft PR if `confidence_score < 0.85` or if auth/migration files are touched.
6. **Observability Event Emission:** Every node entry, tool call, retry, and sandbox `stdout/stderr` chunk MUST emit a structured `TraceEvent` to the incident's async pub/sub channel so the frontend updates live.
7. **Hybrid Integration Configuration:** Resolve every GitHub, observability, webhook, and LLM setting through `app.core.config_resolver.resolve_project_config()` (encrypted PostgreSQL first, `.env` fallback). Agents and Phase 3/4 tools MUST consume `ResolvedProjectConfig` and MUST NOT read `settings.github_token`, `settings.default_repo_url`, or other integration credentials directly. Persist secrets only with `app.core.security.encrypt_secret`; mask them in API responses and retain existing ciphertext when updates send an empty or masked value. Sandbox containers never receive database sessions or integration secrets. See `AGENTS.md` for the full contract.

## 6. Coding Conventions
- Use strict type hints everywhere (`mypy`-clean) and Pydantic `BaseModel` for all LLM structured outputs.
- Wrap all external HTTP/LLM/GitHub calls with exponential backoff retry (`tenacity`).
- Never hardcode API keys, repo URLs, or model names; load via `app/config.py` and resolve per-project integration values through the hybrid resolver.
- Whenever adding a new dependency to `pyproject.toml` or `package.json`, append it to `DISCLOSURES.md`.