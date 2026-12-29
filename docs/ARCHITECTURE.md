# VeriFix Architecture

VeriFix is a self-healing SRE copilot. It watches an observability provider
(Sentry), turns incoming errors into deduplicated incidents, and runs an agent
pipeline that reproduces the bug, patches the code, verifies the fix, and opens
a pull request for a human to approve.

- **Machine-readable diagram:** [`architecture.dbml`](architecture.dbml) —
  Architecture DBML for [dbdiagram](https://dbdiagram.io). Every element and
  link carries a `source:` property pointing at the file and line it was read
  from, so the diagram can be regenerated from the code.

  ```bash
  npm install -g dbdiagram      # once
  dbdiagram validate docs/architecture.dbml --json
  dbdiagram push docs/architecture.dbml --name "VeriFix"
  ```

## The five moving parts

| Part | What it is | Where it lives |
|---|---|---|
| **Frontend** | Next.js command center. Client-side `fetch` + `EventSource`; no server-side data access. | `frontend/src/` |
| **Backend** | One FastAPI process: REST API, webhook ingest, the LangGraph orchestrator, SSE streaming, and the Docker sandbox driver. | `backend/app/` |
| **Pipeline** | `triage → reproduce → patch ⇄ verify → open_pr`, with `escalate` as the terminal branch. | `backend/app/orchestrator/graph.py:52` |
| **Sandbox** | Ephemeral, offline, non-root Docker containers that run the repo's own tests. | `backend/app/sandbox/` |
| **Connectors** | GitHub App and Sentry Public Integration, both installed with one click and stored per workspace. | `backend/app/integrations/` |

## Request flow

### 1. An error arrives

```
Sentry / simulator  ──POST /api/v1/webhooks/sentry──▶  backend
```

`backend/app/api/webhooks.py:323` is the single ingest entry point. It has two
paths:

- **Sentry Public Integration.** The payload is verified against
  `settings.sentry_client_secret` with HMAC-SHA256 in constant time, the
  installation UUID resolves to a workspace, and a matching active `Project`
  must exist in that workspace. Unknown installs, bad signatures and unlinked
  projects fail closed — 401 or 404, never a guess.
- **Legacy payloads.** These resolve the project from `X-Verifix-Repo`,
  `X-Verifix-Service`, the `repo_url` / `service_name` query parameters, the
  payload's own service identifiers, or the first active project, and then
  verify `X-API-Key` or an HMAC signature against the *resolved* project's
  webhook secret.

Either way the payload is then scrubbed, parsed, fingerprinted and deduplicated
before it becomes an incident (`backend/app/ingestion/service.py:137`). The
fingerprint is a SHA-256 over the exception plus the top three in-app frames
(`backend/app/ingestion/deduplicator.py:35`), and Redis `SETNX` with a TTL is
the dedup gate.

### 2. A remediation run starts

The incident gets a durable `RemediationRun` row, and the actual work is
handed to a FastAPI background task — the HTTP response returns 202 first
(`backend/app/api/webhooks.py:545`, `backend/app/api/incidents.py:342`).

`RemediationService.run` takes a Redis distributed lock keyed
`verifix:remediation:<incident>` (`backend/app/orchestrator/service.py:41`),
then, before the graph starts:

1. builds the repo-aware sandbox image (`backend/app/orchestrator/service.py:444`),
2. resolves the project's configuration (`:445`),
3. clones the repo into a per-run directory (`:500`),
4. compiles the LangGraph graph (`:488`) and streams it with `astream` (`:568`).

LangGraph checkpoints live in PostgreSQL through `AsyncPostgresSaver`
(`backend/app/orchestrator/checkpointer.py:55`), which is what makes
`retry` and `resume` possible: a run can restart from a named stage instead of
from the top.

### 3. The agents run

| Stage | Agent | Sandbox? | LLM? | Source |
|---|---|---|---|---|
| 1 | **Triage** — reads repo and observability evidence, produces a root-cause hypothesis | no | yes | `backend/app/agents/triage.py` |
| 2 | **Reproducer** — LLM writes a regression test, runs it, confirms it fails for the right reason | yes | yes | `backend/app/agents/reproducer.py` |
| 3 | **Patch** — captures a test baseline, asks for a diff, applies it through `DiffGuard` | yes | yes | `backend/app/agents/patcher.py` |
| 4 | **Verify** — deterministic; re-runs the repro and the full suite, diffs the JUnit reports | yes | no | `backend/app/agents/verifier.py` |
| 5 | **Pull Request** — branch, commit, push, open the PR | no | no | `backend/app/agents/pull_request.py` |
| — | **Escalate** — final trace event and the outbound notification | no | no | `backend/app/agents/escalation.py` |

The graph is cyclic on purpose (`backend/app/orchestrator/graph.py:80`, `:118`):
a patch that does not verify goes back to the patcher, and a reproducer that
cannot produce a failing test escalates instead of guessing.

### 4. A human decides

The pull request agent stops at `awaiting_approval`. `POST
/api/v1/incidents/{id}/approve` and `/reject` (`backend/app/api/hitl.py:33`)
resolve it. Reject closes the real PR — unless the workspace is a demo
workspace, which is governed by `DEMO_OPEN_REAL_PR`.

## The sandbox boundary

This is the part of the system worth being strict about, because it decides
whether the agent can be trusted with a repository.

- **Offline.** `network_mode="none"` (`backend/app/sandbox/runner.py:201`).
  A sandboxed container cannot reach GitHub, Sentry, the LLM provider, or the
  database.
- **Non-root.** `user="verifix"`, `cap_drop=["ALL"]`,
  `security_opt=["no-new-privileges:true"]` (`runner.py:202`-`:209`).
- **No secrets.** The environment is exactly `SAFE_RUNTIME_ENV`
  (`runner.py:42`). The GitHub token, the LLM key and the Sentry token stay on
  the host side, in the HTTP clients that need them.
- **No bind mounts.** The workspace is tar-streamed into the container with
  `put_archive` (`runner.py:212`) and artifacts are copied back the same way.
  The container never sees the host filesystem.
- **Ephemeral.** `container.remove(force=True)` in a `finally` block
  (`runner.py:259`).
- **Limited.** 512 MB, 1 CPU, 256 PIDs, `tmpfs /tmp` at 64 MB
  (`docker-compose.yml:57`).

Images are built by `SandboxImageBuilder.build()` and
`build_from_profile()` (`backend/app/sandbox/builder.py:91`, `:117`) and
nothing else — agents, routes and tools never call `docker build` directly.
A repo-aware `SandboxProfile` picks the base image from the per-ecosystem
allowlist in `app/sandbox/ecosystems.BASE_IMAGE_PATTERNS`, adds a dependency
layer keyed on the manifest fingerprint, and produces a deterministic tag
`verifix-sbx-<project-slug>:<hash>` labelled `managed_by=verifix`.

## Configuration resolution

There is one path for reading integration settings, and it is
`app.core.config_resolver.resolve_project_config()`
(`backend/app/core/config_resolver.py:504`).

Configuration is a hub-and-spoke schema: `Project` is the hub, and
`VcsIntegration`, `ObservabilityIntegration`, `LlmIntegration` and
`NotificationIntegration` are the four spokes. A set spoke wins
(`source = "database"`); an unset spoke falls back to `.env`
(`source = "env"` or `"none"`). `ResolvedProjectConfig` carries a `sources`
map so a caller can always tell where a value came from.

The rule that keeps this honest: agent and tool code never reads
`settings.github_token`, `settings.observability_*`, `settings.llm_*` or
`settings.notification_*` directly. It reads `config.vcs`, `config.observability`,
`config.llm`, `config.notification` and `config.sandbox` from the resolved
object. That is why the LLM model is per project rather than hardcoded: it
comes from `config.llm.fast_model` for triage and
`config.llm.reasoning_model` for root cause, patching and verification.

Secrets are persisted only through `encrypt_secret`, and `GET` endpoints
return a `*_hint`, never plaintext.

## Multi-tenancy

Every tenant-owned table carries `workspace_id` with a CASCADE foreign key to
`workspaces.id`. Requests resolve the caller through `get_current_tenant` /
`get_current_workspace`; a missing session is 401, and naming a workspace the
user is not a member of is 403. Every query and mutation for a tenant-owned
table filters by the active workspace.

The session is an HS256 JWT in the HttpOnly `verifix_session` cookie. It
carries the user id and the active workspace as signed claims, and
`X-Workspace-ID` is only an override — it is still validated against
`workspace_members`. Switching workspace reissues the cookie.

## Data flow for the trace stream

Every stage publishes a `RemediationEvent`: it is written to PostgreSQL first,
then fanned out on the Redis channel `verifix:incident:<id>:events`
(`backend/app/orchestrator/events.py:54`). The SSE endpoint replays the
durable rows and then follows the channel, falling back to DB polling
(`backend/app/api/stream.py:49`). `Last-Event-ID` is honoured, so a browser
that reconnects resumes where it left off. Caddy sets `flush_interval -1` for
`text/event-stream` so nothing buffers the events (`Caddyfile:10`).

## Deployment shapes

**Local (Docker Compose).** `postgres`, `redis`, `backend`, `frontend` and
`demo-target-service` (`docker-compose.yml`). The backend mounts the Docker
socket, so sandbox containers run on the same host.

**Production (Azure VM).** The backend, Caddy, and a self-hosted Redis 7
container (AOF persistence, internal network only) run on the VM; PostgreSQL
is Neon (`docker-compose.prod.yml`). Caddy terminates TLS and proxies to
`backend:8000`. The frontend is on Vercel and rewrites `/api/*` to the API
origin so the browser sees a single site (`frontend/next.config.ts:3`).

**Demo workspace.** Read-only for anything that leaves the workspace:
connector installs, BYOK keys, and sandbox profile mutations answer 403. With `DEMO_OPEN_REAL_PR=false`
(the default) the PR stage reuses the real title/body builder but persists
`pr_mode="simulated"` with `pr_url=NULL`, and no GitHub write API is called at
all.

## Where to look next

| Question | File |
|---|---|
| What does the pipeline do, in order? | `backend/app/orchestrator/graph.py` |
| How is a run driven, locked, retried? | `backend/app/orchestrator/service.py` |
| What can run inside the sandbox? | `backend/app/sandbox/runner.py` |
| Where do settings come from? | `backend/app/core/config_resolver.py` |
| How is a webhook authenticated and routed? | `backend/app/api/webhooks.py` |
| What does a connector install do? | `backend/app/integrations/`, `backend/app/api/integrations_*.py` |
| What are the data models? | `backend/app/models/`, `backend/migrations/versions/` |
