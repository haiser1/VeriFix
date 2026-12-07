# DISCLOSURES

All first-party application code, prompts, orchestration logic, and UI in this
repository is written from scratch during December 2026 for the Zyrelyx Global
AI Hackathon. This file records every third-party library, SDK, API, Docker
image, and foundation model used by the project, as required by the hackathon
compliance rules.

_Last updated: Phase 2 hybrid integration refactor (December 2026)._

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

Transitive dependencies resolved by `uv` and `npm` are pinned in the committed
`backend/uv.lock`, `demo-target-service/uv.lock`, and `frontend/package-lock.json`
files; the tables above list direct dependencies and Docker base images only.
FastAPI's bundled test client comes from Starlette (BSD-3-Clause).

## Docker images

| Image | Purpose | License notes |
| --- | --- | --- |
| python:3.12-slim | Backend / demo service runtime base | Python Software Foundation License and Debian OSS licenses |
| postgres:16-alpine | Primary datastore | PostgreSQL License |
| redis:7-alpine | Deduplication / rate-limit state | BSD-3-Clause (Redis 7.2 and earlier) |
| verifix-sandbox:latest | Ephemeral test sandbox, built from `backend/sandbox/Dockerfile` (Python 3.12 slim + pytest/FastAPI/Pydantic/httpx) | Python Software Foundation License and Debian OSS licenses |

The backend image additionally installs the Debian `git` and `ca-certificates`
packages for repository operations, and installs the `cryptography` wheel through
`pip`/`uv`. The sandbox image installs only Python packages and is run with
`network_mode=none`; it never receives GitHub, observability, or LLM secrets.

## External APIs and foundation models

- **GitHub REST API** (`https://api.github.com`, version `2022-11-28`) is used in
  Phase 2 to create audited Draft/Ready pull requests and to test repository
  access from the integrations API. Authentication uses a user-supplied
  `GITHUB_TOKEN` from the environment or a per-project token stored
  Fernet-encrypted in PostgreSQL. Raw tokens are never logged or returned by the
  API; responses only contain masked values.
- **Observability and LLM integration settings** can be stored encrypted through
  `ProjectIntegration`. No observability enrichment API or foundation-model API
  is called yet; these fields are configuration for Phase 3.
- **No foundation-model APIs are integrated yet.** Ingestion, sandbox execution,
  patch validation, and Git operations are deterministic and local.
- Planned for later phases (must be re-disclosed before submission): one or more
  hosted foundation-model APIs for triage/patch generation, Sentry-compatible API
  for span/log enrichment, and an OpenTelemetry-compatible trace backend.
