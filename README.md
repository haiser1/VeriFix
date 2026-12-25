# VeriFix — Self-Healing SRE & Incident Triage Copilot

Self-healing incident triage for observability platforms: ingest Sentry-style or
OpenTelemetry error webhooks, mask secrets **before** persistence/LLM access,
deduplicate with Redis, and run remediation tooling in an isolated Docker
sandbox: clone a repo at a commit, validate and apply a patch, execute tests, and
prepare audited Draft PRs through a cyclic multi-agent workflow with human
approval.

> Submission target: Zyrelyx Global AI Hackathon, Dec 31 2026.
> Build roadmap: `25_day_implementation_plan.md` · Agent contract: `AGENTS.md` ·
> Project context: `project_context_for_ai_coding_agents.md` · Third-party log:
> `DISCLOSURES.md`.

## Current status — Phase 5 hardening (multi-tenant auth, connectors, and docs)

> Known Phase 3 limitations and deferred follow-ups:
> `PHASE3_SHORTCOMINGS.md`.

Phase 1 (ingestion foundation):

- Monorepo: `backend/`, `frontend/`, `demo-target-service/`, `docker-compose.yml`
- Seed target service with 3 intentional bugs + simulator for Sentry/OTel payloads
- Pre-LLM secret/PII scrubber and Redis SHA-256 deduplicator (900 s window)
- `POST /api/v1/webhooks/ingest` persists scrubbed incidents to PostgreSQL
- Verify: 10 identical webhooks create exactly **one** incident row and increment
  its occurrence counter; stored payloads contain no raw secrets.

Phase 2 (sandbox + remediation tools):

- `SandboxRunner`: workspace streamed into an ephemeral container with
  `network_mode=none`, 512 MB memory, 1 CPU, `cap_drop=ALL`, a hard 30 s timeout,
  scrubbed logs, and guaranteed `remove(force=True)` cleanup.
- `DiffGuard`: `git apply --check`, max 5 changed files, `ast.parse` for Python
  files, path-traversal/symlink/binary/submodule rejection.
- `GitOps`: shallow clone at a specific commit, `log`/`blame`, branch
  `fix/sre-copilot-*`, commit, and token-authenticated fetch/push (never main).
- `GitHubPRClient`: Draft/Ready policy (confidence + sensitive files), audit-ready
  PR body, and exponential-backoff retries.
- `Project` + four spoke tables (`VcsIntegration`, `ObservabilityIntegration`,
  `LlmIntegration`, `NotificationIntegration`) replace the flat integration
  model. Database values take precedence, unset domains fall back to `.env`, and
  `ResolvedProjectConfig` tracks per-domain sources.
- Integration configuration is split by category:
  CRUD under `/api/v1/integrations/{vcs,observability,llm,notifications}` and
  `/api/v1/projects` manages each provider independently and returns only
  `*_hint` values, never plaintext. `GET /api/v1/projects/{id}/resolved-status`
  reports effective configuration sources, and category `test` endpoints verify
  providers without exposing secrets. Updates retain existing ciphertext when
  clients send masks or empty strings.
- End-to-end clone, sandbox, patch, branch, commit, push, and live PR creation
  were verified against the standalone `haiser1/verifix-demo-target` repository.

Phase 3 (cyclic LangGraph engine):

- `IncidentState` is a typed LangGraph state with an additive trace-event
  reducer; `AsyncPostgresSaver` persists checkpoints in production and
  `InMemorySaver` is used for SQLite/tests.
- `TriageAgent`, `ReproducerAgent`, `PatcherAgent`, and `VerifierAgent` run as a
  bounded cycle with `max_attempts = 3`, normalized stderr SHA-256 stagnation
  detection, confidence scoring, and deterministic sandbox verification.
- `project_detector` auto-detects Python, JavaScript/TypeScript, Go, Rust,
  Java/Kotlin, Ruby, PHP, .NET, C/C++, Swift, Elixir, and Dart manifests and
  injects the language, framework, test runner, and verification command into
  every agent prompt. Reproduction tests use ecosystem-specific paths and
  commands; per-project `test_command_override` remains authoritative.
- `PullRequestAgent` commits the verified patch and opens the audited GitHub PR;
  `EscalationAgent` terminates unsafe/unreproducible runs. The generated
  reproduction test lives in `.verifix/repro/` and is excluded from every
  commit, diff, and PR: it is a VeriFix artifact, not a repository test.
- Bounded tools: OTLP/Sentry-compatible span/log enrichment, repository-confined
  code slices, `git blame`, symbol search, and stack-frame evidence.
- Every node transition, tool call, retry, sandbox result, and error emits a
  scrubbed `TraceEvent` to `verifix:incident:<id>:events` for the Phase 4 SSE UI.
- `POST /api/v1/incidents/{incident_id}/remediate` queues a remediation run and
  persists incident status transitions through the graph.
- LLM access is provider-neutral (OpenAI-compatible Chat Completions:
  OpenAI, OpenRouter, Groq, Ollama, or a custom gateway) and consumes encrypted
  per-project `ResolvedProjectConfig` values.
- Sandbox images are built from the project's own manifests and lockfiles:
  Python requirements/pyproject/Pipfile dependencies, Node lockfile installs,
  and Go module downloads are layered onto the configured or auto-detected
  toolchain image and cached by dependency fingerprint. Python images retain
  the ecosystem defaults (`fastapi`, `httpx`, `pydantic`, `pytest`,
  `sentry-sdk`, `uvicorn`) and Node.js images include `tsx` and `vitest`.
  Linked sandbox profiles can still extend the package list per project.
- Creating a `Project` auto-provisions a repo-aware sandbox profile: the
  backend reads the GitHub tree and manifests, resolves the runtime version
  (`python:3.13-slim`, `node:22-alpine`, `golang:1.26-alpine`), detects the
  package manager and native OS packages, and builds a cached per-project image
  that is refreshed before each remediation when the manifests changed.
- Confidence is documented as a deterministic heuristic policy, not a calibrated
  probability. Components are emitted in trace events and the PR body states
  that human approval remains authoritative.
- Verification is a baseline differential: the unpatched suite is captured as a
  JUnit report, the patched suite is captured the same way, and the two are
  compared. Pre-existing failures and environment errors are reported as such
  instead of being counted as regressions, and a patch is blocked only by
  regressions it actually introduced. When a report cannot be produced, the
  verdict stays explicitly unverified rather than green.

Phase 4 (live trace UI and human approval):

- `GET /api/v1/incidents/{incident_id}/stream?run_id=&last_event_id=` streams the
  durable PostgreSQL event history, then live Redis events. It honors
  `Last-Event-ID`/`last_event_id`, de-duplicates by `event_id`, emits `status`
  frames whenever the run status changes, falls back to DB polling when Redis is
  unavailable, sends heartbeats, and closes with a terminal `done` frame.
- The Next.js command center lists incidents with status filters, deduplication
  counts, service/environment, last-seen time, and run history; it preserves the
  selected incident in the URL. Run status updates arrive over SSE, with a slower
  30-second HTTP fallback for incident metadata.
- React Flow renders `Ingest → Triage → Reproduce → Patch → Verify → Open PR →
  Human review`, driven by trace events and verifier retry attempts.
- The trace console replays durable events, then follows the live SSE stream,
  with filters, expandable payloads, and auto-follow.
- The diff inspector renders the final verified patch, changed files, confidence,
  and retry history. `POST /api/v1/incidents/{id}/approve` and `/reject` append a
  `hitl` audit event and update the run/incident atomically. Approval marks the
  incident `resolved` without merging; rejection marks it `escalated`, records
  the reason, and closes the linked PR when credentials allow.
- `POST /api/v1/demo/simulate` is disabled unless `ENABLE_DEMO_ENDPOINTS=true`.
  It ingests a seeded promo, FX, or inventory payload, deduplicates through the
  existing path, and optionally queues remediation.

Demo Workspace and the read-only `/demo` replay:

- `POST /api/v1/workspaces/demo` idempotently creates one isolated Demo
  Workspace per signed-in user: a `verifix-demo` project and a sample incident
  already at the review gate, so the Command Center is never empty. The caller's
  session switches to it and the response carries the Command Center URL.
- Demo workspaces are read-only for anything that leaves the workspace
  (GitHub/Sentry installs, BYOK keys, member invites, repo-backed projects):
  those endpoints answer `403`. Incidents, traces, the seeded scenario injector,
  and local `approve`/`reject` keep working.
- `DEMO_OPEN_REAL_PR=false` (the default) makes the PR stage a **dry run**: no
  branch, commit, PR, close-PR, or delete-branch call is made to GitHub. The run
  persists a complete local preview (`pr_mode="simulated"`, `pr_url=NULL`, plus
  `branch_name`, `pr_title`, `pr_body`, `is_draft`) built by the same title/body
  builder a real PR uses. Set `DEMO_OPEN_REAL_PR=true` to open a real draft PR
  against the configured demo target repo instead (`pr_mode="real"`).
- `DEMO_SHOWCASE_PR_URL` optionally links a real, previously recorded PR
  (`https://github.com/<owner>/<repo>/pull/<n>`); it is returned as
  `showcase_pr_url` on simulated runs and is never written into `pr_url`.
- `GET /demo` is a static, read-only replay of one completed run from a
  checked-in JSON fixture. It needs no session, calls no API, and launches a
  private interactive demo workspace through a `Sign in with GitHub` button.
- The single-concurrency demo queue is protected: injecting a scenario while a
  demo run is already `queued`/`running` answers `429`.

Phase 5 (multi-tenant auth, connectors, and hardening):

- Multi-tenant workspaces with GitHub OAuth2 login and an HS256 HttpOnly
  `verifix_session` cookie whose signed claims carry the user id and the active
  workspace id. Every request resolves its tenant from that claim and verifies
  the membership in the database (401 for a missing/invalid session, 403 for a
  workspace the user is not a member of), with a legacy single-tenant fallback
  to the default system workspace.
- One-click GitHub App install flow (RS256 App JWT, Redis-cached installation
  tokens, no plaintext token persistence) and Sentry Public Integration install
  flow (Fernet-encrypted access/refresh tokens refreshed under a per-integration
  lock). Manual `manual_pat` and `manual_token` modes remain supported.
- Public Sentry integration webhooks verify `Sentry-Hook-Signature` in constant
  time and route strictly by `installation.uuid` + project slug within the
  owning workspace; unknown installs/signatures/unlinked projects fail closed.
- Global sandbox presets (`workspace_id IS NULL`) are readable by every
  workspace but mutable only by their owning workspace.
- Fault-tolerance tests cover unreproducible-bug escalation (`needs_human_repro`
  path), stagnant patch early exit, and LLM rate-limit/timeout retry recovery.
- Alembic owns the schema: the revision chain in `backend/migrations/versions`
  creates the tables, upgrades databases created by an earlier release, and
  backfills legacy rows into the default workspace while preserving the
  PostgreSQL NOT NULL/FK guarantees and using compatible UUID columns on
  SQLite.

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    UI[Next.js command center]
    Sentry[Sentry / OTLP webhooks]
    Demo[demo-target-service]
  end
  subgraph Backend[FastAPI backend]
    Auth[GitHub OAuth sessions<br/>workspaces + memberships]
    API[Tenant-scoped REST + SSE]
    Ingest[Scrub + dedup + parse]
    Graph[LangGraph cyclic agents]
    Resolver[ResolvedProjectConfig<br/>5-table hub-and-spoke]
  end
  subgraph Infra
    PG[(PostgreSQL 16)]
    Redis[(Redis 7)]
    Docker[Ephemeral sandbox<br/>Docker socket]
  end
  GitHub[GitHub App / PR API]
  LLM[OpenAI-compatible LLM]
  UI --> Auth
  UI --> API
  Sentry --> Ingest
  Demo --> Sentry
  Auth --> PG
  API --> PG
  API --> Redis
  API --> Graph
  Graph --> Resolver
  Graph --> Docker
  Graph --> GitHub
  Graph --> LLM
  Ingest --> PG
  Ingest --> Redis
  Graph --> PG
```

## Prerequisites

- **Docker Engine 24+** with Docker Compose v2
- **Git**
- **Python 3.12 + [uv](https://docs.astral.sh/uv/)** for the incident simulator
  and for running services outside Docker
- **Node.js 20+ and npm** for frontend development
- Free host ports: `8000` (copilot API), `8001` (demo service), `3000`
  (frontend dev), `6379` (Redis), `55432` (PostgreSQL)

## Quick start (Docker Compose)

```bash
git clone git@github.com:haiser1/VeriFix.git
cd VeriFix
docker compose up --build -d
docker compose ps
curl http://localhost:8000/healthz
```

The backend container mounts `/var/run/docker.sock` so it can create ephemeral
sandbox containers. Sandbox images are built per project from the repository
manifests; the integration fixtures build their own per-ecosystem images from
`backend/tests/fixtures/images/`.

### Repo-aware auto-provisioned sandbox builder

When a `Project` is created from a GitHub `repo_url`, the backend reads the
repository's file tree and manifest contents over the GitHub REST API (no full
clone) and creates an `auto_repo` sandbox profile:

| Ecosystem | Manifests read | Runtime resolution | Image |
| --- | --- | --- | --- |
| Go | `go.mod`, `go.sum`, `.go-version` | `.go-version` → `toolchain goX.Y.Z` → `go X.Y` | `golang:<major.minor>-alpine` |
| Python | `pyproject.toml`, `requirements*.txt`, `poetry.lock`, `uv.lock`, `.python-version`, `runtime.txt` | `.python-version` → `runtime.txt` → `requires-python` | `python:<major.minor>-slim` |
| Node.js | `package.json`, `.nvmrc`, `.node-version`, lockfiles | `.nvmrc` → `.node-version` → `engines.node` | `node:<major>-alpine` |

The package manager (`pip`/`poetry`/`uv`, `npm`/`pnpm`/`yarn`, `go`) and the
native OS packages the project needs (`libpq-dev`/`gcc` for `psycopg`,
`build-essential`/`libssl-dev` for `cryptography`, `python3`/`make`/`g++` for
Node's `bcrypt`/`sharp`, and so on) are detected from the same manifests.

Base images are accepted only when they match a per-ecosystem regex
(`^python:3\.\d{2}(\.\d+)?-slim$`, `^node:\d{2}-alpine$`,
`^golang:(1\.\d{2}(\.\d+)?-)?alpine$`), so a new runtime release works without a
backend change while an untrusted registry is still blocked. If a dynamic tag
does not exist on Docker Hub, the builder retries once against the stable
fallback (`python:3.12-slim`, `node:22-alpine`, `golang:alpine`).

Images are tagged `verifix-sbx-<project-slug>:<hash>` and cached on the host.
Before each remediation the builder re-reads the repository manifests and
rebuilds only when they changed. Images labelled `managed_by=verifix` that no
longer belong to any profile are removed automatically, dangling layers are
pruned, and `docker image prune` never touches official base images.

Sandbox containers always run with `network_mode=none`, a non-root `verifix`
user, memory/CPU limits, a fixed safe environment (no GitHub, LLM, Sentry, or
database secrets), and guaranteed container removal.
Docker socket access is effectively root-equivalent on the host, so run this
stack only on a trusted development machine.

Expected health response:
`{"status":"ok","database":"up","redis":"up"}`.

Trigger the seeded production bugs and emit realistic Sentry + OTLP payloads
(requires `uv`):

```bash
cd demo-target-service
uv run python scripts/simulate_incident.py \
  --copilot-url http://localhost:8000 \
  --demo-url http://localhost:8001 \
  --scenario all --source both --repeat 1
```

The simulator sends synthetic Sentry/OTel webhook payloads. To report the
service's real errors, traces, and logs to Sentry, set `SENTRY_DSN` (and
optionally `SENTRY_ENVIRONMENT`, `SENTRY_RELEASE`,
`SENTRY_TRACES_SAMPLE_RATE`) before `docker compose up`. The local stack samples
every trace; use `0.1` in production. Standard library logs at INFO and above go
to Sentry Logs, while unhandled exceptions are captured as Sentry issues so
issue webhook alerts fire. Request bodies and automatic user info are disabled.
Without a DSN the FastAPI service runs normally and Sentry stays disabled.

Inspect stored incidents and integration configuration, then queue remediation:

```bash
curl 'http://localhost:8000/api/v1/incidents?limit=20'
curl http://localhost:8000/api/v1/incidents/<incident_id>
curl -X POST http://localhost:8000/api/v1/incidents/<incident_id>/remediate
curl http://localhost:8000/api/v1/projects
curl http://localhost:8000/api/v1/integrations/vcs
```

Create provider spoke records, then attach them to a project hub:

```bash
curl -X POST http://localhost:8000/api/v1/integrations/vcs \
  -H 'Content-Type: application/json' \
  -d '{"name":"acme-github","token":"<token>"}'
curl -X POST http://localhost:8000/api/v1/integrations/observability \
  -H 'Content-Type: application/json' \
  -d '{"name":"acme-sentry","api_url":"https://sentry.example.com/api/0/projects/acme/widgets/","api_token":"<token>","webhook_secret":"<secret>"}'
curl -X POST http://localhost:8000/api/v1/integrations/llm \
  -H 'Content-Type: application/json' \
  -d '{"name":"acme-openai","provider":"openai","fast_model":"gpt-4.1-mini","reasoning_model":"gpt-4.1","api_key":"<key>"}'
curl -X POST http://localhost:8000/api/v1/projects \
  -H 'Content-Type: application/json' \
  -d '{"name":"acme","repo_url":"acme/widgets","vcs_integration_id":"<vcs-uuid>","observability_integration_id":"<observability-uuid>","llm_integration_id":"<llm-uuid>"}'
curl http://localhost:8000/api/v1/projects/<project_id>/resolved-status
```

Webhook ingestion resolves the active project from `X-Verifix-Repo`,
`X-Verifix-Service`, `?repo_url=` / `?service_name=`, or the first active
project, then falls back to `.env`. For Sentry, append
`?service_name=<project-service-name>` to the integration's webhook URL
(for example `.../api/v1/webhooks/ingest?service_name=verifix-demo`), because
Sentry event payloads identify the project numerically. Set `WEBHOOK_API_KEY`
(or an observability integration `webhook_secret`) to require a matching
`X-API-Key` header or HMAC-SHA256 signature.

Stop the stack (keep data) or reset everything:

```bash
docker compose down
docker compose down -v
```

Note: host port 5432 is mapped to **55432** by Compose to avoid clashing with a
local PostgreSQL installation.

## Local development setup

### 1. Configure environment

```bash
cp .env.example backend/.env
```

The defaults point at Compose's host-mapped PostgreSQL
(`postgresql+asyncpg://verifix:verifix@localhost:55432/verifix`) and Redis
(`redis://localhost:6379/0`). Set `WEBHOOK_API_KEY` to require an `X-API-Key`
header on webhook ingestion.

For Phase 2/3, set `GITHUB_TOKEN` in the environment or `backend/.env` to enable
private-repo fetch/push and live PR creation. Use a classic token with `repo`
scope or a fine-grained token with **Contents: write** and **Pull requests:
write** for the target repository. Never commit the token. `ALLOW_LOCAL_REPOS`
stays `false` outside tests, and `GITHUB_PR_BASE_BRANCH` defaults to `main`.

For live Phase 3 remediation, configure `LLM_PROVIDER` (`openai`,
`openai_compatible`, `openrouter`, `groq`, `google`, or `ollama`), `LLM_MODEL`, and
`LLM_API_KEY` in the environment or through `/api/v1/integrations/llm`; set
`LLM_API_BASE` for a custom OpenAI-compatible gateway. The Phase 3 DoD uses a
scripted deterministic LLM and does not require a hosted model or API key.

Per-project VCS, observability, webhook, LLM, and notification credentials are
stored through the spoke endpoints above (`webhook_secret` lives on the
observability integration). Active database values take precedence; blank
fields fall back to environment settings. Secrets are Fernet-encrypted at rest
and only masked values are returned by the API. Set
`VERIFIX_ENCRYPTION_KEY` in `backend/.env` for local runs, or in the
shell/root `.env` consumed by Docker Compose, to persist encrypted values across
restarts. If it is empty, startup generates an ephemeral key and logs a warning;
generate a stable key with
`uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.

### Multi-tenant sign-in and 1-click connectors

Single-tenant self-hosted installs keep working without configuration: until the
first GitHub OAuth user signs in, requests fall back to the seeded default
workspace. To enable workspaces and the 1-click connectors, set in the root
`.env` / `backend/.env`:

```bash
JWT_SECRET_KEY=<long random secret>
FRONTEND_URL=https://your-frontend.example.com
BACKEND_PUBLIC_URL=https://api.example.com
# Use "none" when the frontend and the API are on different sites.
SESSION_COOKIE_SAMESITE=lax
GITHUB_CLIENT_ID=<GitHub OAuth App client id>
GITHUB_CLIENT_SECRET=<GitHub OAuth App client secret>
GITHUB_APP_ID=<GitHub App numeric id>
GITHUB_APP_SLUG=<GitHub App slug>
GITHUB_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----\n...\n-----END RSA PRIVATE KEY-----"
SENTRY_APP_SLUG=<Sentry app slug>
SENTRY_CLIENT_ID=<Sentry app client id>
SENTRY_CLIENT_SECRET=<Sentry app client secret>
```

- GitHub OAuth callback URL: `{backend}/api/v1/auth/github/callback`.
- GitHub App install callback URL: `{backend}/api/v1/integrations/github/callback`.
- Sentry Public Integration callback URL: `{backend}/api/v1/integrations/sentry/callback`.
- The Sentry webhook URL is `{backend}/api/v1/webhooks/sentry`; configure the
  same client secret as `SENTRY_CLIENT_SECRET` so HMAC verification succeeds.
- The session cookie carries the signed user id and active workspace id, so the
  browser sends no credential header. Missing sessions return 401, and a
  workspace the user is not a member of returns 403. The header
  `X-Workspace-ID` is an optional override for API clients and is still
  checked against the membership table.

### 2. Start dependencies

```bash
docker compose up -d postgres redis
```

### 3. Run the backend

```bash
cd backend
uv sync --python 3.12
uv run uvicorn app.main:app --reload --port 8000
```

Database tables are created and upgraded by Alembic when
`RUN_MIGRATIONS_ON_STARTUP=true`: startup runs `alembic upgrade head` against
`DATABASE_URL`. The revision chain lives in `backend/migrations/versions` and
replaces the hand-written migration code of earlier releases:

| Revision | What it does |
| --- | --- |
| `0001_core_schema` | Creates every table and index the application needs. Tables are created only when missing, so a database from an earlier release is not overwritten. |
| `0002_legacy_schema_upgrades` | Brings a database created by an earlier release up to date: adds missing columns, adds `workspace_id` to every tenant-owned table, backfills legacy rows into the default workspace, creates the missing indexes, and enforces the PostgreSQL NOT NULL/foreign-key guarantees. |
| `0003_legacy_integration_data` | Copies legacy `project_integrations` rows into the five-table hub/spoke schema, preserving the Fernet ciphertext. The legacy table is left intact. |

Every step is skipped when the database already has it, so re-running the chain
is safe. Migration failures fail closed before remediation starts.

To run the migrations by hand:

```bash
cd backend
uv run alembic upgrade head          # apply the chain
uv run alembic current               # show the applied revision
uv run alembic history               # list the chain
uv run alembic check                 # detect schema drift against the models
```

### Backend Sentry reporting

The backend reports its own errors, traces, and INFO+ logs to Sentry. Set
`SENTRY_DSN` (and optionally `SENTRY_TRACES_SAMPLE_RATE`, default `0.1`) in the
backend environment; the Docker Compose backend reads `BACKEND_SENTRY_DSN` and
`BACKEND_SENTRY_TRACES_SAMPLE_RATE` so the backend's errors do not land in the
demo target service's Sentry project. Without a DSN, Sentry stays disabled.

Standard library logs at INFO and above go to Sentry Logs, carrying the
`request_id`, `incident_id`, `run_id`, and `component` bound to the current
context, and unhandled request exceptions are captured as Sentry issues so
issue webhook alerts fire. Every event and log is passed through the ingestion
scrubber before it leaves the process, and request bodies and automatic user
info collection are disabled.

### Upgrade and secret-rotation runbook

1. Back up PostgreSQL and keep the existing `VERIFIX_ENCRYPTION_KEY` available.
2. Deploy the new backend with `RUN_MIGRATIONS_ON_STARTUP=true`; startup applies
   the revision chain, creates the five tables and copies legacy integration
   rows.
3. Verify `GET /api/v1/projects` and each `/api/v1/integrations/...` endpoint
   returns records with `*_hint` values and no plaintext.
4. To rotate a secret, PUT/PATCH a new value to the relevant integration
   endpoint. Sending an empty string or a mask keeps the existing ciphertext.
5. Sentry webhook URL/secret rotation still requires the Sentry UI because the
   current API token lacks integration-mutation permission; update the URL and
   secret there, then store the same webhook secret through the VeriFix API.

### 4. Run the demo target service

```bash
cd demo-target-service
cp .env.example .env
uv sync --python 3.12
uv run --env-file .env uvicorn app.main:app --reload --port 8001
```

Set `SENTRY_DSN` in `.env` to enable error, trace, and log reporting. The example
samples every trace locally (`SENTRY_TRACES_SAMPLE_RATE=1.0`); use `0.1` in
production. Leave the DSN blank to run without Sentry.

### Deploy the demo target service to Vercel

The service is Vercel-ready: `app/main.py` exports the FastAPI `app`,
`pyproject.toml` sets `tool.vercel.entrypoint`, and `vercel.json` configures the
function and excludes test/dev files. From `demo-target-service/`:

```bash
vercel link
vercel env add SENTRY_DSN
vercel env add SENTRY_TRACES_SAMPLE_RATE
vercel --prod
```

Set `SENTRY_TRACES_SAMPLE_RATE=0.1` in production and add `SENTRY_RELEASE` if
needed. `SENTRY_ENVIRONMENT` falls back to `DEMO_ENV`, then Vercel's
`VERCEL_ENV` (`production`, `preview`, or `development`), then `production`.
Sentry logs include standard library records at INFO and above; request bodies
and automatic user info remain disabled. See `.env.example` for the full
variable list.

### 5. Run the frontend command center

```bash
cd frontend
npm install
npm run dev
```

The public landing page runs at `http://localhost:3000` and the incident
command center at `http://localhost:3000/dashboard`. The frontend calls the
backend at `http://localhost:8000` by default. Override the API origin when
needed:

```bash
VERIFIX_API_URL=https://verifix.example.com npm run dev
```

Start the demo buttons by enabling the guarded trigger in `backend/.env` (or the
root `.env` used by Compose):

```bash
# .env / backend/.env
ENABLE_DEMO_ENDPOINTS=true
# Demo Workspace dry-run policy: local PR preview (default) or a real PR.
DEMO_OPEN_REAL_PR=false
# Optional link to a real recorded PR, shown next to simulated previews.
DEMO_SHOWCASE_PR_URL=
```

The buttons require an active project (or `DEFAULT_REPO_URL`) so remediation can
resolve VCS, observability, and LLM credentials. If no repo or service is
supplied, the demo endpoint falls back to the most recently created active
project. With no project configured it returns HTTP 422.

Click a demo scenario to ingest the incident and open its live run. The agent
graph and trace console show triage, reproduction, patch/verify retries, and the
approval gate. Approve or reject in the Human review panel. Approval never merges
the pull request; merging remains a GitHub action.

## Judge walkthrough (local or live URL)

1. Open the command center (local `http://localhost:3000`, or the deployed
   `FRONTEND_URL`). Sign in with GitHub when multi-tenant mode is enabled; a
   local self-hosted stack also works in single-tenant fallback mode.
2. Open **Settings / Integrations** to inspect the active workspace and connect
   VCS, observability, LLM, and notification spokes (hints only; secrets never
   render). A project can be created from a GitHub `repo_url`, which provisions
   its sandbox profile.
3. Trigger a seeded production incident with the **Simulate** button (requires
   `ENABLE_DEMO_ENDPOINTS=true`) or run the simulator script against the demo
   service. Confirm deduplication shows one incident with the occurrence count.
4. Watch the live SSE trace: triage, reproduction, patch, verifier retry or
   stagnation escalation, and PR creation. Review the rendered diff and changed
   files, then approve or reject at the human gate; approval leaves the PR open
   for a human to merge on GitHub.
5. For API-level verification, run `curl http://localhost:8000/api/v1/incidents`
   or `GET /api/v1/incidents/{id}/trace`; `GET /healthz` reports database and
   Redis readiness.

### Deploy the full stack to a VPS

The backend container needs `/var/run/docker.sock` for sandbox execution. On a
fresh Linux VM with Docker Compose v2:

```bash
# DNS points api.example.com and app.example.com at the VM.
cp .env.example .env   # set JWT_SECRET_KEY, OAuth/App/Sentry keys, LLM/GitHub keys
docker compose up --build -d
docker compose ps
curl https://api.example.com/healthz
```

Terminate TLS with a reverse proxy (Caddy or nginx) in front of `:8000`
(backend) and `:3000` (frontend, or a production Next.js build), set
`FRONTEND_URL=https://app.example.com`, and
`VERIFIX_API_URL=https://api.example.com`. Never expose PostgreSQL,
Redis, or the Docker socket publicly. Back up PostgreSQL and keep the same
`VERIFIX_ENCRYPTION_KEY` + `JWT_SECRET_KEY` across restarts; rotating the
encryption key without re-encrypting stored secrets fails closed.

### Deploy the backend to an Azure VM via GHCR

`.github/workflows/deploy-backend.yml` runs on pushes to `main` that touch
`backend/**` (plus `docker-compose.prod.yml`, `Caddyfile`, or the workflow
itself): it runs Ruff, mypy, and unit tests, builds and pushes
`ghcr.io/<owner>/verifix-backend:<sha>` to GHCR, then SSHes into the VM to copy
the compose file and Caddyfile and pull/restart the new commit.

VM setup (Ubuntu 24.04 LTS x64, 2 vCPU / 4 GB RAM / 64 GB SSD):

1. Allow inbound TCP 22, 80, and 443 in the Azure NSG.
2. Install Docker Engine with the Compose v2 plugin and let the deploy user run
   `docker`.
3. `mkdir -p /opt/verifix`, copy `.env.prod.example` there as `.env.prod`, and
   fill in the Neon pooled `DATABASE_URL`, Upstash/Layerbase `rediss://`
   `REDIS_URL`, `JWT_SECRET_KEY`, `VERIFIX_ENCRYPTION_KEY`, frontend/CORS URLs,
   and connector/LLM keys.

GitHub repository secrets:

- `VM_HOST`: VM public IP or DNS name
- `VM_USER`: SSH user (e.g. `azureuser`)
- `VM_SSH_KEY`: SSH private key for that user
- `VM_APP_DIR` (optional): compose directory, defaults to `/opt/verifix`
- `VM_KNOWN_HOSTS` (optional): pinned `known_hosts` line(s); otherwise the
  workflow falls back to `ssh-keyscan`

Verify with `curl https://verifix-api.japaneast.cloudapp.azure.com/healthz`.

## Tests and quality checks

```bash
cd backend
uv run pytest -m "not integration"     # fast unit suite (255 passed)
uv run pytest -m integration           # real Docker sandbox checks
uv run mypy app tests
uv run ruff check app tests

cd ../demo-target-service
uv run pytest

cd ../frontend
npm run typecheck
npm run build
```

End-to-end Phase 2 acceptance (requires Docker and a specific reachable commit):

```bash
cd backend
VERIFIX_RUN_DOD=1 \
VERIFIX_DOD_BASE_COMMIT=d855030fdbe141bd2900b1250980a69f3142332e \
VERIFIX_DOD_REPO_URL=https://github.com/haiser1/verifix-demo-target.git \
VERIFIX_DOD_PUSH=1 \
VERIFIX_DOD_PR=1 \
GITHUB_TOKEN=... \
uv run pytest -m dod -s
```

The DoD test supports both the VeriFix monorepo (`demo-target-service/`) and the
standalone target repository layout. Without `VERIFIX_DOD_PUSH`/`VERIFIX_DOD_PR`,
the network and PR steps are skipped; the GitHub API client is also covered by
mocked tests.

End-to-end Phase 3 acceptance (scripted deterministic LLM + Docker; live PR with
the stored integration or `GITHUB_TOKEN`):

```bash
cd backend
VERIFIX_RUN_DOD=1 \
VERIFIX_DOD_PR=1 \
VERIFIX_DOD_BASE_COMMIT=27e24020365af017a9f2471cb6a6c926b1c8eeae \
VERIFIX_DOD_REPO_URL=https://github.com/haiser1/verifix-demo-target.git \
uv run pytest tests/test_phase3_dod.py -q -s
```

Set `VERIFIX_DOD_PR=0` (or leave unset) to exercise the full graph, sandbox
self-healing, branch/commit, and a mocked PR without pushing. Live mode resolves
the GitHub token through the hybrid integration resolver (set
`VERIFIX_ENCRYPTION_KEY` and a reachable PostgreSQL) or `GITHUB_TOKEN`.

## Phase 1 acceptance evidence (verified Dec 2026)

| Check | Result |
| --- | --- |
| Backend test suite | 18 passed; mypy strict and ruff clean |
| Demo service tests | 6 passed (3 normal flows, 3 seeded bugs) |
| Frontend scaffold | `npm run typecheck` and `npm run build` pass |
| 10 identical Sentry webhooks | 1 incident row, occurrence count 10 (1 accepted, 9 duplicate) |
| Secret masking before storage | email, password, DB password, API key, GitHub token, JWT all absent |
| Redis dedup window | `verifix:dedup:<fp>` present with TTL 893 s (900 s configured) |
| Cross-source dedup | Sentry and OTLP payloads for the same bug share one incident |
| Seeded bugs reproduced live | promo omitted, EUR total, empty inventory each return HTTP 500 |

## Phase 2 acceptance evidence (verified Dec 2026)

| Check | Result |
| --- | --- |
| Backend unit suite | 63 passed; mypy strict (`app` + `tests`) and ruff clean |
| Hybrid integration tests | Encryption round-trip/masking, DB precedence, per-field env fallback, API mask retention, mocked connection test |
| Docker integration suite | 4 passed: demo pytest, network isolation, timeout kill, failure cleanup |
| Sandboxed demo tests | 6 passed in **1.68 s** (hard limit 5 s) |
| Containerized backend | Sandbox smoke test passed in **1.12 s** via mounted Docker socket |
| Containerized integrations API | Health `ok`; provider PUT/GET returned masks only; PostgreSQL stored Fernet ciphertext (`gAAAAA…`), not plaintext |
| DoD clone | GitHub clone resolved exactly `d855030fdbe141bd2900b1250980a69f3142332e` |
| DiffGuard | Sample patch validated, applied, and patched test passed |
| GitOps | Created `fix/sre-copilot-phase2do`, committed `5f78d48`, and pushed to `haiser1/verifix-demo-target` |
| GitHub PR client | Mocked creation, retry, auth-error, and Draft-policy tests pass |
| Live PR creation | [PR #1](https://github.com/haiser1/verifix-demo-target/pull/1) created against `main`, one added test file, mergeable state clean |

## Phase 3 acceptance evidence (verified Dec 2026)

| Check | Result |
| --- | --- |
| Backend unit suite | 138 passed; mypy strict (`app` + `tests`) and ruff clean |
| Agent/tool coverage | State/event reducers, LLM client, checkpointer URL conversion, bounded code/observability tools, triage/reproduce/patch/verify/PR/escalation, retry/stagnation routing, service persistence, runtime detection matrix |
| Multi-language sandbox | Python, Node 22, Go, Rust, and Java each run in their own per-ecosystem fixture image with failing-test-to-passing verification integration tests; Ruby/PHP/Elixir/.NET/C/C++/Maven/Gradle remain runtime-detection only |
| Docker integration suite | 9 passed, 2 skipped (sandbox isolation, Node/Go/Rust/Java reproduction-to-verification); local Phase 3 DoD passed with `VERIFIX_DOD_PR=0` |
| Phase 3 DoD clone | GitHub clone resolved exactly `27e24020365af017a9f2471cb6a6c926b1c8eeae` (current remote `main`) |
| Bug reproduction | Generated pytest regression returned 500 before the patch and 201 after it |
| First patch failure | Verifier rejected the first valid-but-incomplete patch; attempt 2 fixed the root cause |
| Generated patch | 4 files changed: `app/orders.py`, `tests/test_phase3_repro.py`, `tests/test_seeded_bugs.py`, `tests/test_observability.py` |
| Live PR creation | [PR #2](https://github.com/haiser1/verifix-demo-target/pull/2) opened on `fix/sre-copilot-p3c0940e`; mergeable, clean, non-draft |
| Test doubles | DoD uses a scripted deterministic LLM; no hosted model API is required for reproducibility |

## Phase 4 acceptance evidence (verified Dec 2026)

| Check | Result |
| --- | --- |
| Backend unit suite | 159 passed, 11 deselected; mypy strict (`app` + `tests`) and ruff clean |
| SSE stream tests | Replay, live delivery, reconnect cursor, missing incident/run, `status` transitions, terminal `done`, and Redis-outage DB polling fallback |
| Live SSE smoke | Replayed persisted trace, then delivered live events with `id`, `event: trace`, JSON data, and terminal `done`; quoted `Last-Event-ID` reconnect verified |
| Incident command center | Headless-browser checked incident queue, status filters, dedup counts, service/environment, last-seen time, run history, and URL persistence |
| Agent graph and trace UI | Screenshot-verified phase states, attempt badges, retry/escalation routing, expandable trace payloads, copyable IDs, and auto-follow behavior |
| Diff and HITL UI | Screenshot-verified patch diff, changed-file list, confidence, retry history, Approve/Reject controls, and PR link |
| HITL API live smoke | On a seeded `awaiting_approval` run, approval returned HTTP 200, marked run/incident `resolved`, appended a `hitl` audit event (`decision=approved`), and left the PR open; test state was restored afterward |
| Demo trigger | `POST /api/v1/demo/simulate` created and queued promo, FX, and inventory incidents through the existing ingest/remediation path with `ENABLE_DEMO_ENDPOINTS=true` |
| Frontend quality | `npm run typecheck` and `npm run build` pass; keyboard-accessible controls and responsive layouts included |
| Live hosted-model note | Free hosted models are non-deterministic (empty or malformed output) and escalated correctly in live runs; the deterministic test suite remains the reproducibility gate |
