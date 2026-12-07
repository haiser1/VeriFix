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

## Current status — Phase 2 complete (sandboxed remediation + hybrid integrations)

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
- `ProjectIntegration` + `resolve_project_config`: encrypted PostgreSQL settings
  with per-field `.env` fallback and source tracking; `GitOps` and
  `GitHubPRClient` consume the resolved config instead of direct settings reads.
- `GET/POST/PUT /api/v1/integrations` return masked secrets, retain existing
  ciphertext when updates send masks/empty strings, and
  `POST /api/v1/integrations/test` verifies GitHub and observability endpoints.
- End-to-end clone, sandbox, patch, branch, commit, push, and live PR creation
  were verified against the standalone `haiser1/verifix-demo-target` repository.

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
docker build -t verifix-sandbox:latest backend/sandbox
docker compose up --build -d
docker compose ps
curl http://localhost:8000/healthz
```

The backend container mounts `/var/run/docker.sock` so it can create ephemeral
sandbox containers. The `verifix-sandbox:latest` image must exist on the host
before running remediation; rebuild it after changing `backend/sandbox/`.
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

Inspect stored incidents and integration configuration:

```bash
curl 'http://localhost:8000/api/v1/incidents?limit=20'
curl http://localhost:8000/api/v1/incidents/<incident_id>
curl http://localhost:8000/api/v1/integrations
```

Webhook ingestion resolves configuration in this order: `X-Verifix-Repo`
header, `?repo_url=` query parameter, then the first active integration, then
`.env`. Set `WEBHOOK_API_KEY` (or a per-project `webhook_secret`) to require a
matching `X-API-Key` header.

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

For Phase 2, set `GITHUB_TOKEN` in the environment or `backend/.env` to enable
private-repo fetch/push and live PR creation. Use a classic token with `repo`
scope or a fine-grained token with **Contents: write** and **Pull requests:
write** for the target repository. Never commit the token. `ALLOW_LOCAL_REPOS`
stays `false` outside tests, and `GITHUB_PR_BASE_BRANCH` defaults to `main`.

Per-project GitHub, observability, webhook, and LLM credentials can also be
stored through `/api/v1/integrations`. Active database values take precedence;
blank fields fall back to environment settings. Secrets are Fernet-encrypted at
rest and only masked values are returned by the API. Set
`VERIFIX_ENCRYPTION_KEY` in `backend/.env` for local runs, or in the
shell/root `.env` consumed by Docker Compose, to persist encrypted values across
restarts. If it is empty, startup generates an ephemeral key and logs a warning;
generate a stable key with
`uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.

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

Database tables are created automatically when `CREATE_TABLES_ON_STARTUP=true`.

### 4. Run the demo target service

```bash
cd demo-target-service
uv sync --python 3.12
uv run uvicorn app.main:app --reload --port 8001
```

### 5. Run the frontend scaffold

```bash
cd frontend
npm install
npm run dev
```

The dashboard runs at `http://localhost:3000`. Full incident UI arrives in
Phase 4.

## Tests and quality checks

```bash
cd backend
uv run pytest -m "not integration"     # fast unit suite (63 passed)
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
| Containerized integrations API | Health `ok`; POST/GET returned masks only; PostgreSQL stored Fernet ciphertext (`gAAAAA…`), not plaintext |
| DoD clone | GitHub clone resolved exactly `d855030fdbe141bd2900b1250980a69f3142332e` |
| DiffGuard | Sample patch validated, applied, and patched test passed |
| GitOps | Created `fix/sre-copilot-phase2do`, committed `5f78d48`, and pushed to `haiser1/verifix-demo-target` |
| GitHub PR client | Mocked creation, retry, auth-error, and Draft-policy tests pass |
| Live PR creation | [PR #1](https://github.com/haiser1/verifix-demo-target/pull/1) created against `main`, one added test file, mergeable state clean |
