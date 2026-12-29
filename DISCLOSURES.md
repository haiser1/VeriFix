# DISCLOSURES

All first-party application code, prompts, orchestration logic, and UI in this
repository is written from scratch during December 2026 for the Zyrelyx Global
AI Hackathon. This file records every third-party library, SDK, API, Docker
image, and foundation model used by the project, as required by the hackathon
compliance rules.

_Last updated: Alembic schema migrations, multi-tenant auth, 1-click connectors,
and Phase 5 hardening (December 2026)._

## Python packages (backend + demo target service)

| Package | Version constraint | Purpose | License | Source |
| --- | --- | --- | --- | --- |
| fastapi | >=0.115 | HTTP API framework | MIT | https://github.com/fastapi/fastapi |
| uvicorn[standard] | >=0.30 | ASGI server | BSD-3-Clause | https://github.com/encode/uvicorn |
| pydantic | >=2.8 | Data validation / structured models | MIT | https://github.com/pydantic/pydantic |
| pydantic-settings | >=2.4 | Typed environment configuration | MIT | https://github.com/pydantic/pydantic-settings |
| sqlalchemy[asyncio] | >=2.0.32 | Async ORM / persistence | MIT | https://github.com/sqlalchemy/sqlalchemy |
| asyncpg | >=0.29 | PostgreSQL async driver | Apache-2.0 | https://github.com/MagicStack/asyncpg |
| redis | >=5.0 | Async Redis client (dedup, rate limits) | MIT | https://github.com/redis/redis-py |
| httpx | >=0.27 | Async HTTP client | BSD-3-Clause | https://github.com/encode/httpx |
| tenacity | >=8.5 | Exponential-backoff retries | Apache-2.0 | https://github.com/jd/tenacity |
| docker | >=7.0 | Docker Engine SDK for ephemeral sandboxes | Apache-2.0 | https://github.com/docker/docker-py |
| cryptography | >=42.0 | Fernet encryption for project integration secrets | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| pyjwt | >=2.8 | HS256 session JWT for the multi-tenant sign-in cookie | MIT | https://github.com/jpadilla/pyjwt |
| sentry-sdk | >=3.0 | Optional Sentry error, trace, and log reporting in the backend and the demo target service | MIT | https://github.com/getsentry/sentry-python |
| langgraph | >=0.2 | Cyclic multi-agent state machine and checkpointing | MIT | https://github.com/langchain-ai/langgraph |
| langgraph-checkpoint-postgres | >=2.0 | Durable LangGraph checkpoints in PostgreSQL | MIT | https://github.com/langchain-ai/langgraph |
| psycopg[binary] | >=3.2 | PostgreSQL driver used by the LangGraph checkpointer | LGPL-3.0-only | https://github.com/psycopg/psycopg |
| alembic | >=1.13 | Schema migrations (versioned revisions run at startup) | MIT | https://github.com/sqlalchemy/alembic |

## Python dev/test packages

| Package | Version constraint | Purpose | License | Source |
| --- | --- | --- | --- | --- |
| pytest | >=8.2 | Test runner | MIT | https://github.com/pytest-dev/pytest |
| pytest-asyncio | >=0.24 | Async test support | Apache-2.0 | https://github.com/pytest-dev/pytest-asyncio |
| fakeredis | >=2.23 | In-process Redis for unit tests | BSD-3-Clause | https://github.com/cunla/fakeredis-py |
| aiosqlite | >=0.20 | SQLite async driver for tests | MIT | https://github.com/omnilib/aiosqlite |
| mypy | >=1.11 | Static type checking | MIT | https://github.com/python/mypy |
| ruff | >=0.5 | Linting | MIT | https://github.com/astral-sh/ruff |
| uv | current | Python env/dependency manager | Apache-2.0 / MIT | https://github.com/astral-sh/uv |

## Frontend packages (scaffolded in Phase 1, expanded in Phase 4)

| Package | Version constraint | Purpose | License | Source |
| --- | --- | --- | --- | --- |
| next | ^15.5.0 | React framework (App Router) | MIT | https://github.com/vercel/next.js |
| react / react-dom | ^19.1.0 | UI runtime | MIT | https://github.com/facebook/react |
| typescript | ^5.7 | Typed JavaScript | Apache-2.0 | https://github.com/microsoft/TypeScript |
| tailwindcss | ^3.4 | Utility-first CSS | MIT | https://github.com/tailwindlabs/tailwindcss |
| postcss | ^8.4 | CSS transformation | MIT | https://github.com/postcss/postcss |
| autoprefixer | ^10.4 | CSS vendor prefixes | MIT | https://github.com/postcss/autoprefixer |
| @xyflow/react | ^13.0 | Agent execution graph and viewport controls | MIT | https://github.com/xyflow/xyflow |
| lucide-react | ^1.89 | Accessible icon set for dashboard controls | ISC | https://github.com/lucide-icons/lucide |

Transitive dependencies resolved by `uv` and `npm` are pinned in the committed
`backend/uv.lock`, `demo-target-service/uv.lock`, and `frontend/package-lock.json`
files; the tables above list direct dependencies and Docker base images only.
FastAPI's bundled test client comes from Starlette (BSD-3-Clause). LangGraph's
transitive packages (including `langchain-core`, `langsmith`, and
`orjson`) are recorded in `backend/uv.lock`; `langchain-core` is MIT,
`langsmith` is MIT, and `orjson` is Apache-2.0/MIT. Alembic pulls in `mako`
(Apache-2.0) as a transitive dependency for rendering revision templates;
`mako` is recorded in `backend/uv.lock`.

## Docker images

| Image | Purpose | License notes |
| --- | --- | --- |
| python:3.12-slim | Backend / demo service runtime base | Python Software Foundation License and Debian OSS licenses |
| postgres:16-alpine | Primary datastore | PostgreSQL License |
| redis:7-alpine | Deduplication, rate limits, distributed locks, pub/sub, and remediation queue state (AOF in production) | BSD-3-Clause (Redis 7.2 and earlier) |
| python:3.11-slim / python:3.12-slim | Allowlisted Python base images for configurable sandbox profiles | Python Software Foundation License and Debian OSS licenses |
| node:20-alpine / node:22-alpine | Allowlisted Node.js base images for configurable sandbox profiles | MIT and Alpine OSS licenses |
| golang:1.22-alpine / golang:1.23-alpine | Allowlisted Go base images for configurable sandbox profiles | BSD-3-Clause and Alpine OSS licenses |
| verifix-sbx-&lt;ecosystem&gt;:&lt;hash&gt; | Deterministic per-profile sandbox images built on demand from the allowlisted base images, configured system/language packages, and the generated non-root Dockerfile | Python Software Foundation License, MIT, BSD-3-Clause, and the respective upstream runtime/tool licenses |
| verifix-fixture-&lt;ecosystem&gt;:latest | Integration test fixture images built from `backend/tests/fixtures/images/&lt;ecosystem&gt;/Dockerfile` (python:3.12-slim, node:22-alpine, golang:alpine, Alpine 3.21 with cargo/rust, Alpine 3.21 with openjdk21-jdk) | Python Software Foundation License, MIT, BSD-3-Clause, Apache-2.0, and Alpine OSS licenses |

The backend image additionally installs the Debian `git` and `ca-certificates`
packages for repository operations, and installs the `cryptography` wheel through
`pip`/`uv`. Each sandbox image installs the language runtime and test tools
listed above, is run with `network_mode=none`, and never receives GitHub,
observability, or LLM secrets. Project dependencies must already be present in
the copied workspace (for example `node_modules` or vendored modules), because
the sandbox cannot download packages.

Configurable sandbox profiles build `verifix-sbx-*` images on demand from
allowlisted base images at `/api/v1/sandboxes`. Builds run on the host Docker
daemon and may access package registries; execution containers remain offline,
non-root, memory/CPU limited, secret-free, and are always removed. Profiles are
stored in PostgreSQL and linked to projects through `projects.sandbox_profile_id`.
Connection tests for notification webhooks persist only the test timestamp and
ok/error status; the webhook URL remains encrypted.

## External APIs and foundation models

- **GitHub REST API** (`https://api.github.com`, version `2022-11-28`) is used in
  Phases 2 and 3 to clone repositories, push `fix/sre-copilot-*` branches, create
  audited Draft/Ready pull requests, and test repository access from the
  integrations API. Authentication uses a user-supplied `GITHUB_TOKEN` from the
  environment or a per-project token stored Fernet-encrypted in PostgreSQL. Raw
  tokens are never logged or returned by the API; responses only contain masked
  values.
- **Demo Workspace PR policy.** A demo workspace makes no GitHub write call
  while `DEMO_OPEN_REAL_PR=false` (the default): the PR stage persists a local
  preview (`pr_mode="simulated"`, `pr_url=NULL`) and never creates a branch,
  commit, or pull request. `DEMO_SHOWCASE_PR_URL` is an optional display-only
  link to a real recorded pull request; it is validated as a GitHub PR URL and is
  never stored in `pr_url`. The static `/demo` replay page renders a checked-in
  JSON fixture and calls no API.
- **GitHub App** (`https://api.github.com/app/installations/<id>` and
  `.../access_tokens`) is used for the 1-click connector. The App's RSA private
  key signs a short-lived RS256 App JWT; the backend exchanges it for a
  per-installation access token that is cached in Redis. The GitHub OAuth2
  endpoint (`https://github.com/login/oauth/access_token`) signs a user in and
  mints the HttpOnly session cookie that scopes every request to one
  workspace. Both are opt-in and only used when the corresponding settings are
  configured.
- **Sentry Public Integration** (`https://sentry.io/api/0/sentry-app-installations/`)
  is used for the 1-click observability connector. The install callback
  exchanges its code for an access/refresh token pair, both stored
  Fernet-encrypted; the pair is refreshed automatically before the access
  token expires. Inbound hooks are verified with the HMAC-SHA256
  `Sentry-Hook-Signature` against the client secret.
- **Backend Sentry reporting** (`sentry-sdk`) sends the VeriFix backend's own
  errors, traces, and INFO-and-above standard-library logs to a user-supplied
  `SENTRY_DSN`. It is opt-in: with no DSN the SDK is never initialized and
  nothing leaves the process. The backend uses its own Sentry project
  (`BACKEND_SENTRY_DSN` in Docker Compose) so backend errors do not land in the
  monitored demo target service's project. Every event and log passes through
  the ingestion scrubber before it is sent (`before_send` / `before_send_log`),
  request bodies are disabled (`max_request_body_size="never"`), automatic
  user-info collection is disabled (`data_collection={"user_info": False}`),
  and the log context (`request_id`, `incident_id`, `run_id`, `component`) is
  attached as attributes. The trace sample rate is user-configurable
  (`BACKEND_SENTRY_TRACES_SAMPLE_RATE`, default `0.1`).
- **Observability enrichment APIs** are read-only, bounded HTTP calls to a
  user-configured Sentry-compatible or OTLP-compatible endpoint. Responses are
  scrubbed again before they can reach an LLM. The endpoint and bearer token are
  resolved through the encrypted per-project integration configuration.
- **Vercel** is an optional hosting platform for the demo target service. It runs
  the FastAPI app as a Python Vercel Function, configured by
  `demo-target-service/vercel.json` and `tool.vercel.entrypoint`; Sentry and
  other runtime values are user-supplied environment variables.
- **Foundation-model APIs** are accessed through an OpenAI-compatible Chat
  Completions interface (for example OpenAI, OpenRouter, Groq, a local Ollama
  server, or a self-hosted compatible gateway). The provider, model, and API key
  are user-supplied and resolved per project; the optional transport base URL
  and timeout limits are environment settings. Keys are encrypted at rest or read
  from environment settings, never logged, and never exposed to the sandbox.
  Prompts and responses are scrubbed before persistence/publication.
  The Phase 3 acceptance test uses a scripted deterministic LLM instead of a
  hosted model so the self-healing behavior is reproducible without external
  model spend or availability.
- No model weights, training data, or proprietary datasets are bundled with this
  repository. Ingestion, patch validation, sandbox execution, and Git operations
  are deterministic and local.

## Brand assets

The VeriFix logo (mark, glyph, lockups, favicons, and PNG exports under
`frontend/public/brand/` and `frontend/src/app/`) is original artwork authored
for this repository. The mark is hand-built SVG geometry — an open verification
ring (cyan to emerald) enclosing a check — and is not derived from any
third-party icon set or logo. The wordmark is the project name set in **Noto
Sans Bold** (SIL Open Font License 1.1, https://fonts.google.com/noto) and
converted to SVG outlines, so the shipped logo carries no font dependency.

