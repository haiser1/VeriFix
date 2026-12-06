# VeriFix — Self-Healing SRE & Incident Triage Copilot

Self-healing incident triage for observability platforms: ingest Sentry-style or
OpenTelemetry error webhooks, mask secrets **before** persistence/LLM access,
deduplicate with Redis, and (in later phases) reproduce, patch, verify, and open
Draft PRs through a cyclic multi-agent workflow with human approval.

> Submission target: Zyrelyx Global AI Hackathon, Dec 31 2026.
> Build roadmap: `25_day_implementation_plan.md` · Agent contract:
> `project_context_for_ai_coding_agents.md` · Third-party log: `DISCLOSURES.md`.

## Current status — Phase 1 complete (foundation + ingestion)

- Monorepo: `backend/`, `frontend/`, `demo-target-service/`, `docker-compose.yml`
- Seed target service with 3 intentional bugs + simulator for Sentry/OTel payloads
- Pre-LLM secret/PII scrubber and Redis SHA-256 deduplicator (900 s window)
- `POST /api/v1/webhooks/ingest` persists scrubbed incidents to PostgreSQL
- Verify: 10 identical webhooks create exactly **one** incident row and increment
  its occurrence counter; stored payloads contain no raw secrets.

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

Inspect stored incidents:

```bash
curl 'http://localhost:8000/api/v1/incidents?limit=20'
curl http://localhost:8000/api/v1/incidents/<incident_id>
```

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
uv run pytest
uv run mypy app
uv run ruff check app tests

cd ../demo-target-service
uv run pytest

cd ../frontend
npm run typecheck
npm run build
```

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
