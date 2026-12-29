# VeriFix — Self-Healing SRE & Incident Triage Copilot

Self-healing incident triage for observability platforms: ingest Sentry-style or
OpenTelemetry error webhooks, mask secrets **before** persistence/LLM access,
deduplicate with Redis, and run remediation tooling in an isolated Docker
sandbox: clone a repo at a commit, validate and apply a patch, execute tests, and
prepare audited Draft PRs through a cyclic multi-agent workflow with human
approval.

> **Zyrelyx Global AI Hackathon Submission** (deadline: Dec 31, 2026)

| Resource | Link |
| --- | --- |
| **Live App** | https://veri-fix-five.vercel.app |
| **Read-Only Replay (no login)** | https://veri-fix-five.vercel.app/demo |
| **Source Repository** | https://github.com/haiser1/VeriFix |
| **Real Workspace PR #20 (video demo)** | https://github.com/haiser1/verifix-demo-target/pull/20 |
| **Interactive Architecture Diagram** | https://dbdiagram.io/d/6b2e0a01555b7e4987744800 |
| **Technical Walkthrough Video** | https://youtu.be/R_Vp-01HWS4 |

Build roadmap: `25_day_implementation_plan.md` · Agent contract: `AGENTS.md` ·
Project context: `project_context_for_ai_coding_agents.md` · Third-party log:
[`DISCLOSURES.md`](DISCLOSURES.md).

## Features

- **Ingestion** — Two verified paths into `backend/app/api/webhooks.py`:
  `POST /api/v1/webhooks/sentry` (Sentry Public Integration with constant-time
  `Sentry-Hook-Signature` HMAC-SHA256 verification and installation UUID scoping)
  and `POST /api/v1/webhooks/ingest` (Sentry-style or OTLP payloads protected by
  `X-API-Key` or HMAC-SHA256). Payloads are scrubbed before persistence/LLM
  access and deduplicated in Redis (`SETNX`, SHA-256 over exception + top 3
  in-app frames, 900 s window).
- **Sandbox + guardrails** — Ephemeral container with `network_mode=none`,
  `user=verifix`, `cap_drop=ALL`, `no-new-privileges`, `512m` RAM / `1 CPU` /
  `256 PIDs`, `tmpfs /tmp` (64 MB), allowlisted `SAFE_RUNTIME_ENV` (zero GitHub,
  LLM, or Sentry secrets injected), tar-streamed workspace via `put_archive` (no
  host bind mounts), and `force=True` cleanup in `finally`. `DiffGuard` enforces
  `git apply --check`, `DIFF_MAX_FILES=5`, `MAX_PATCH_BYTES=524288`, `ast.parse`,
  path/symlink/binary rejection, and blocks edits to the reproduction test.
  `GitOps` clones at a commit and pushes to `fix/sre-copilot-*` (never `main`).
- **Cyclic agent engine** — `Triage → Reproduce → Patch ⇄ Verify → Open PR`
  (with `Escalate` as terminal branch) in LangGraph with `max_attempts=3`,
  stderr SHA-256 stagnation detection, confidence scoring, and
  `AsyncPostgresSaver` checkpoints. Reproduction writes an isolated regression
  test and proves it fails for the right reason before any patch is proposed;
  verification runs a deterministic baseline-vs-patched JUnit differential (no
  LLM judge) so only newly introduced regressions block a patch.
- **Repo-aware sandbox** — creating a project from a GitHub `repo_url` reads the
  tree/manifests and auto-provisions a per-project image (Python, Node, Go, plus
  Rust/Java fixtures), refreshed when manifests change.
- **Live trace UI + HITL** — Next.js command center with SSE trace streaming
  (`GET /api/v1/incidents/{id}/stream`), a React Flow agent graph, diff
  inspector, and `POST /api/v1/incidents/{id}/approve|reject`. Approval marks the
  incident resolved but never merges.
- **Multi-tenant** — workspaces with GitHub OAuth2 sessions, one-click GitHub App
  and Sentry integration installs, and per-project Fernet-encrypted credentials
  (masked in every API response).
- **Demo** — an isolated Demo Workspace per user with dry-run PR previews, a
  guarded `POST /api/v1/demo/simulate`, and a static read-only `/demo` replay.

## Architecture

> Full write-up: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · Interactive
> diagram: [dbdiagram.io/d/6b2e0a01555b7e4987744800](https://dbdiagram.io/d/6b2e0a01555b7e4987744800)
> · Source: [`docs/architecture.dbml`](docs/architecture.dbml) (with `source:`
> citations back to the code).

```mermaid
flowchart TB
  subgraph C["Clients & Triggers"]
    direction LR
    UI["Next.js Command Center<br/>React Flow + SSE"] ~~~ Demo["demo-target-service<br/>orders-api :8001"] ~~~ WH["Sentry / OTLP Webhooks"]
  end

  subgraph B["FastAPI Backend (Edge & API)"]
    direction LR
    Auth["GitHub OAuth2 & Tenancy<br/>HttpOnly JWT · workspaces"] ~~~ API["Tenant REST + SSE<br/>HITL Approve / Reject"] ~~~ Ingest["Ingestion Gate<br/>HMAC · Scrub · SHA-256"]
  end

  subgraph E["Remediation Engine (Host-Side)"]
    direction LR
    Graph["LangGraph Cyclic Engine<br/>max_attempts=3 · Checkpoints"] ~~~ Resolver["ResolvedProjectConfig<br/>5-table hub · Fernet"] ~~~ Guard["DiffGuard & GitOps<br/>patch limits · branch only"]
  end

  subgraph I["Platform Infra"]
    direction LR
    PG[("PostgreSQL 16<br/>State · Events · Checkpoints")] ~~~ Redis[("Redis 7 · AOF in prod<br/>Streams Queue · Dedup · Locks · Pub/Sub")] ~~~ Docker["Ephemeral Docker Sandbox<br/>network_mode=none · non-root"]
  end

  subgraph X["External Services (called host-side only, never from sandbox)"]
    direction LR
    GitHub["GitHub App / PR API<br/>fix/sre-copilot-* · Draft PR"] ~~~ Sentry["Sentry API<br/>async enrichment"] ~~~ LLM["OpenAI-Compatible LLM<br/>BYOK per project"]
  end

  C -->|"HTTPS / webhooks"| B
  B -->|"202 · background task"| E
  E -->|"checkpoints · locks · tar-stream"| I
  I ~~~ X
  B -.->|"host-side API calls<br/>(zero sandbox egress)"| X

  classDef client fill:#f0f9ff,stroke:#0284c7,stroke-width:1.5px,color:#0f172a
  classDef backend fill:#eef2ff,stroke:#4f46e5,stroke-width:1.5px,color:#0f172a
  classDef infra fill:#ecfdf5,stroke:#059669,stroke-width:1.5px,color:#0f172a
  classDef external fill:#fffbeb,stroke:#d97706,stroke-width:1.5px,color:#0f172a

  class UI,Demo,WH client
  class Auth,API,Ingest,Graph,Resolver,Guard backend
  class PG,Redis,Docker infra
  class GitHub,Sentry,LLM external
```

**Remediation pipeline**

```mermaid
flowchart TB
  subgraph S1[" "]
    direction LR
    Triage["1 · Triage"] -->|"hypothesis"| Repro["2 · Reproduce"]
  end

  subgraph S2[" "]
    direction LR
    Patch["3 · Patch"] -->|"diff valid"| Verify["4 · Verify"]
    Verify -->|"fail · retry (max 3)"| Patch
  end

  subgraph S3[" "]
    direction LR
    PR["5 · Open Draft PR"] --> HITL{"Human Review"}
    HITL -->|"Approve"| Done(["Resolved"])
    HITL -->|"Reject"| Closed(["Closed"])
  end

  In(["Verified Incident"]) --> S1
  S1 --> S2
  S2 --> S3
  Esc["Escalate"]
  S1 -.-> Esc
  S2 -.-> Esc
  S3 -.-> Esc

  classDef stage fill:#eef2ff,stroke:#4f46e5,stroke-width:1.5px,color:#0f172a
  classDef gate fill:#ecfdf5,stroke:#059669,stroke-width:1.5px,color:#0f172a
  classDef stop fill:#fffbeb,stroke:#d97706,stroke-width:1.5px,color:#0f172a
  classDef term fill:#f8fafc,stroke:#475569,stroke-width:1.5px,color:#0f172a

  class Triage,Repro,Patch,Verify,PR stage
  class HITL gate
  class Esc stop
  class In,Done,Closed term
```

> _Production note:_ Caddy terminates TLS in front of FastAPI (`flush_interval -1`
> for SSE). Redis 7 runs self-hosted on the VM with AOF persistence and no
> published host port. Demo Workspaces keep `DEMO_OPEN_REAL_PR=false` (local PR
> previews only). Outbound notification webhooks are disabled by default
> (`ENABLE_NOTIFICATION_INTEGRATIONS=false`).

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
git clone https://github.com/haiser1/VeriFix.git
cd VeriFix
docker compose up --build -d
docker compose ps
curl http://localhost:8000/healthz   # {"status":"ok","database":"up","redis":"up"}
```

Then open `http://localhost:3000/dashboard` (command center) and
`http://localhost:3000` (landing page).

The backend container mounts `/var/run/docker.sock` so it can create ephemeral
sandbox containers. Sandbox images are built per project from the repository
manifests. Docker socket access is effectively root-equivalent on the host, so
run this stack only on a trusted machine.

Trigger the seeded production bugs and emit realistic Sentry + OTLP payloads
(requires `uv`):

```bash
cd demo-target-service
uv run python scripts/simulate_incident.py \
  --copilot-url http://localhost:8000 \
  --demo-url http://localhost:8001 \
  --scenario all --source both --repeat 1
```

Inspect stored incidents and integration configuration, then queue remediation:

```bash
curl 'http://localhost:8000/api/v1/incidents?limit=20'
curl http://localhost:8000/api/v1/incidents/<incident_id>
curl -X POST http://localhost:8000/api/v1/incidents/<incident_id>/remediate
curl http://localhost:8000/api/v1/projects
```

Webhook ingestion resolves the active project from `X-Verifix-Repo`,
`X-Verifix-Service`, `?repo_url=` / `?service_name=`, or the first active
project, then falls back to `.env`. For Sentry, append
`?service_name=<project-service-name>` to the integration's webhook URL, because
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

```bash
cp .env.example backend/.env
docker compose up -d postgres redis

cd backend
uv sync --python 3.12
uv run uvicorn app.main:app --reload --port 8000
```

Set `GITHUB_TOKEN` (classic `repo` scope, or fine-grained **Contents: write** +
**Pull requests: write**) to enable private-repo fetch/push and live PR creation.
Set `LLM_PROVIDER`/`LLM_MODEL`/`LLM_API_KEY` for live remediation, or use the
scripted deterministic LLM the tests use. Set `VERIFIX_ENCRYPTION_KEY` to persist
encrypted integration secrets across restarts.

Multi-tenant sign-in and 1-click connectors are optional: until the first GitHub
OAuth user signs in, requests fall back to the seeded default workspace. To
enable them, set `JWT_SECRET_KEY`, `FRONTEND_URL`, `BACKEND_PUBLIC_URL`, the
`GITHUB_*` OAuth/App values, and the `SENTRY_*` integration values. Register:

- GitHub OAuth callback: `{backend}/api/v1/auth/github/callback`
- GitHub App install callback: `{backend}/api/v1/integrations/github/callback`
- Sentry integration callback: `{backend}/api/v1/integrations/sentry/callback`
- Sentry webhook: `{backend}/api/v1/webhooks/sentry`

Database tables are created and upgraded by Alembic when
`RUN_MIGRATIONS_ON_STARTUP=true`; the revision chain lives in
`backend/migrations/versions` and every step is idempotent.

Run the demo target service and the frontend:

```bash
cd demo-target-service
cp .env.example .env
uv sync --python 3.12
uv run --env-file .env uvicorn app.main:app --reload --port 8001

cd ../frontend
npm install
npm run dev
```

Enable the demo buttons with `ENABLE_DEMO_ENDPOINTS=true` (and optionally
`DEMO_OPEN_REAL_PR=false` for dry-run PR previews).

## Tests and quality checks

```bash
cd backend
uv run pytest -m "not integration"     # fast unit suite
uv run pytest -m integration           # real Docker sandbox checks
uv run mypy app tests
uv run ruff check app tests

cd ../demo-target-service
uv run pytest

cd ../frontend
npm run typecheck
npm run build
```

End-to-end acceptance tests run the full graph with a scripted deterministic LLM
(and Docker), so self-healing behavior is reproducible without external model
spend:

```bash
cd backend
VERIFIX_RUN_DOD=1 VERIFIX_DOD_PR=0 uv run pytest -m dod -s
```

## Scope & limitations

VeriFix is a working prototype, not an autonomous SRE. These are the real
boundaries of what it does today — stated plainly so nothing here reads as
more capable than it is.

### In scope

- **Target bug classes** — observable, offline-reproducible, localized runtime
  exceptions (e.g., `TypeError`, `KeyError`, explicit validation errors) within
  `DiffGuard` size and file-count limits.
- **Sentry-style and OTLP webhook ingestion** into scrubbed, deduplicated
  incidents.
- **Cyclic agent pipeline** (`Triage → Reproduce → Patch ⇄ Verify → Open PR`)
  with a bounded retry loop, offline sandbox execution, and a human review gate.
- **Per-project configuration** (VCS, observability, LLM; notification spoke
  disabled by default) with database-first precedence and `.env` fallback.
- **Multi-tenant workspaces** with GitHub OAuth2 sign-in and one-click GitHub App
  and Sentry Public Integration installs.

### Deliberately out of scope

- **No auto-merge.** Approval marks the incident resolved and leaves the pull
  request open. Merging stays a human GitHub action, by design.
- **Non-exception and environment-only failures.** Silent logic bugs without
  stack traces, race conditions/concurrency issues, memory leaks, performance
  regressions, production-only database/network outages, and multi-file
  architectural rewrites.
- **No log-shipper daemon.** VeriFix consumes observability webhooks; it does not
  tail raw stdout or log files from a host.
- **No private package registries or custom untrusted base images.** Sandbox
  images build from allowlisted public base images only.
- **Outbound notifications off by default.** Slack/Discord/email webhook spokes
  are scaffolded behind `ENABLE_NOTIFICATION_INTEGRATIONS=false` until
  hardened and tested end-to-end.

### Known limitations & operating defaults

| Area | Limitation / Behavior |
| --- | --- |
| Auto-remediate default | `auto_remediate` is **opt-out** (default `true`, toggled in **Settings → Integrations → Projects**). When on, a **newly accepted** incident is queued automatically by `backend/app/api/webhooks.py`; when off, it waits for `POST /api/v1/incidents/{id}/remediate`. Duplicates only bump the occurrence count. Either way, the **human review gate on the opened Draft PR still applies** — auto-remediate automates triage, patching, and verification, never merging. Demo projects seed with `auto_remediate=false` (runs start via explicit simulate/trigger). |
| Remediation concurrency | `QUEUE_MAX_CONCURRENT` (default `2`, per backend process) caps simultaneously running remediations; additional runs wait in the Redis queue, and the UI shows queue wait plus the configured limit. The cap protects host CPU/memory and Docker sandbox capacity, avoids burst LLM/GitHub API usage, and keeps run latency predictable. |
| Language coverage | Repo-aware `verifix-sbx-*` base-image allowlist covers **Python, Node, and Go**; **Rust and Java** currently have integration-test fixture images only. Ruby, PHP, Elixir, .NET, C/C++, Swift, and Dart are **detected only** (injected into prompts, no offline dependency fixture or per-ecosystem image), so remediation there needs a project-provided image. |
| Java tooling | The Java fixture uses `javac` with a custom command. Maven and Gradle are installed in the fixture image and detection is unit-tested, but there is no offline Maven/Gradle dependency fixture yet. |
| Bun | `bun.lockb` is detected but not installed during image build (`project_dependencies.py` returns no install plan for it). |
| Confidence score | Post-verification confidence is a **deterministic heuristic**, not a calibrated probability: `0.80` base, `+0.20` verified reproduction, `−0.05` per extra attempt, `−0.10` for sensitive files (separate from the initial triage hypothesis score). It is not a guarantee of correctness. |
| Verification verdict | A patch can be *allowed* while the suite is only *partially verified* — pre-existing baseline failures are tolerated rather than counted as regressions, and an unreadable JUnit report leaves the verdict explicitly `unverified`, never green. |
| LLM output quality | Hosted model output is non-deterministic: free-tier models can return empty or malformed responses. The pipeline retries within a bounded budget and escalates rather than guessing; deterministic acceptance uses the scripted LLM in the test suite. |
| Sandbox images | Large, and rebuilding them needs Docker disk headroom. Dependency installation runs with **network access during image build only** — execution containers are always offline (`network_mode=none`). |
| Sentry integration | The integration token cannot mutate app settings, so rotating the webhook URL/secret or fully uninstalling from Sentry still requires the Sentry UI (VeriFix disconnect clears local credentials and ignores orphaned hooks). |
| Legacy schema | The legacy `project_integrations` table is unused at runtime and intentionally retained after migration to the hub/spoke schema; dropping it is a separate cleanup step. |
| Host security | The backend mounts `/var/run/docker.sock`, which is effectively root-equivalent on the host. Run the stack only on a trusted machine. |
| Demo workspace | Read-only for anything leaving the workspace: connector installs, BYOK keys, sandbox profile mutations, and member invites answer `403`. With `DEMO_OPEN_REAL_PR=false` no GitHub write API is called, and the demo queue is single-concurrency (`429` while a demo run is `queued`/`running`). |
| Payload size | Ingest bodies over `MAX_PAYLOAD_BYTES` (1 MB default) are rejected. |

## Hackathon requirement map

Submission target: **Zyrelyx Global AI Hackathon**, deadline Dec 31 2026
(22:15 WIB / 20:45 IST). Judging weights and where each is satisfied:

| Weight | Requirement | Where it is satisfied |
| --- | --- | --- |
| **Technical Architecture & Engineering Depth (35%)** | Stateful multi-agent cyclic orchestration, deterministic tool guardrails, fault tolerance, state persistence, clean modular code, zero thin prompt wrappers | `backend/app/orchestrator/graph.py` (cyclic `patch ⇄ verify`), `backend/app/orchestrator/checkpointer.py` (`AsyncPostgresSaver`), `backend/app/sandbox/runner.py` (isolation), `backend/app/sandbox/diff_guard.py` (patch limits), `backend/app/ingestion/scrubber.py` + `deduplicator.py` (deterministic pre-LLM gates). |
| **Innovation & Originality (25%)** | Hypothesis-driven bug reproduction in an isolated sandbox before patch generation | `backend/app/agents/reproducer.py` writes a regression test and proves it fails for the right reason inside the offline sandbox; `backend/app/agents/verifier.py` compares baseline vs patched JUnit reports so only introduced regressions block a patch. |
| **Real-World Utility & Scalability (25%)** | Secret redaction, deduplication, rate-limit resilience, Human-in-the-Loop PR gates | Scrubbing before persistence/LLM (`ingestion/scrubber.py`), Redis SHA-256 dedup with 900 s window (`ingestion/deduplicator.py`), `tenacity` backoff on LLM/GitHub calls, `POST /api/v1/incidents/{id}/approve` + `/reject` HITL gate (`backend/app/api/hitl.py`). Approval never merges; merging stays a GitHub action. |
| **Execution & Demo Clarity (15%)** | Live deployed web app, real-time agent trace visualization, end-to-end reproducible demo | Next.js command center + React Flow graph + SSE trace console (`frontend/src/`), `GET /api/v1/incidents/{id}/stream`, guarded `POST /api/v1/demo/simulate`, static `/demo` replay, and the [Judge walkthrough](#judge-walkthrough). |

**Compliance — original build and disclosure.** All first-party application
code, prompts, orchestration logic, and UI in this repository were written from
scratch during December 2026 for this hackathon. Every third-party library, SDK,
API, Docker image, and foundation model is logged in
[`DISCLOSURES.md`](DISCLOSURES.md).

## Judge walkthrough

Pick any of three paths depending on how you want to inspect VeriFix:

### Path A — Instant Replay (zero login, ~30 seconds)
1. Open **https://veri-fix-five.vercel.app/demo**.
2. Inspect the static read-only replay of a complete incident run—scrubbed
   payload, triage hypothesis, reproduction failure, DiffGuard-checked patch,
   baseline-vs-patched verification diff, and PR preview—without signing in or
   making API calls.

### Path B — Live Demo Workspace (interactive, safe simulation)
1. Open **https://veri-fix-five.vercel.app** and click **Sign in with GitHub**.
   Initial OAuth requests **minimal identity scopes only** (`read:user`,
   `user:email`)—no repository access is requested upfront.
2. On `/onboarding`, select **Try Demo Workspace** to launch a private isolated
   workspace (`is_demo=true`).
3. Trigger a seeded crash scenario from the dashboard and watch the live SSE
   trace stream across the React Flow graph (`Triage → Reproduce → Patch ⇄ Verify → PR`).
4. Review the simulated PR preview (`DEMO_OPEN_REAL_PR=false` keeps target repos
   untouched; `pr_mode="simulated"`, `pr_url=NULL`). Outbound notification
   integrations (Slack/Discord/email) are intentionally disabled by default
   (`ENABLE_NOTIFICATION_INTEGRATIONS=false`) to keep the core workflow focused.

### Path C — Local Self-Hosted Stack (Docker Compose)
1. Clone via HTTPS (`git clone https://github.com/haiser1/VeriFix.git`) and run
   `docker compose up --build -d`. Confirm `GET http://localhost:8000/healthz`
   returns `{"status":"ok","database":"up","redis":"up"}`.
2. Open `http://localhost:3000/dashboard`. Before the first GitHub OAuth user
   registers, local mode falls back to a seeded default workspace.
3. Open **Settings / Integrations** to inspect VCS (GitHub App), observability
   (Sentry), and BYOK LLM spokes (masked hints only; plaintext secrets never
   render).
4. Run the incident simulator (`cd demo-target-service && uv run python scripts/simulate_incident.py --copilot-url http://localhost:8000 --demo-url http://localhost:8001 --scenario all --source both --repeat 1`)
   and confirm deduplication folds repeat events into one incident with an
   incremented occurrence count.
5. Watch the live SSE stream (`GET /api/v1/incidents/{id}/stream`) and inspect
   the diff, baseline verification report, and **Approve / Reject** human gate
   (`POST /api/v1/incidents/{id}/approve|reject`). Approval never auto-merges.
