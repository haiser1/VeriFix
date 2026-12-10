# AGENTS.md — VeriFix Engineering Contract

This file is the mandatory contract for every AI coding agent working on
VeriFix. Read `project_context_for_ai_coding_agents.md` and
`25_day_implementation_plan.md` before changing code. Work phase by phase and
stop for human approval at each phase gate.

## Mandatory hybrid integration rules (Phase 3 and Phase 4)

1. **Single resolution path.** Every agent, background job, or tool that needs
   VCS, observability, webhook, LLM, or notification settings MUST call
   `app.core.config_resolver.resolve_project_config(db, repo_url, settings, service_name=...)`
   (or `resolve_project_record(project, settings)` when a `Project` record is
   already loaded). Pass `request.app.state.settings` or the injected `Settings`
   object. Do not create a second precedence mechanism.
2. **Normalized 5-table Hub-and-Spoke schema.** Integration configuration is
   stored across `Project` (`projects` hub) and four spoke tables:
   `VcsIntegration` (`vcs_integrations`), `ObservabilityIntegration`
   (`observability_integrations`), `LlmIntegration` (`llm_integrations`), and
   `NotificationIntegration` (`notification_integrations`). Active `Project`
   relations take precedence (`source = "database"`); unset relations (`None`)
   fall back to `.env` settings (`source = "env"` or `"none"`). Preserve the
   `sources` map (`database | env | none`) on `ResolvedProjectConfig`.
3. **No direct credential reads.** Phase 3/4 agent and tool code MUST NOT read
   `settings.github_token`, `settings.default_repo_url`,
   `settings.webhook_api_key`, `settings.observability_*`, `settings.llm_*`, or
   `settings.notification_*` directly. Read them from `ResolvedProjectConfig`
   instead: `config.vcs` (`provider`, `api_url`, `token`),
   `config.observability` (`provider`, `api_url`, `logs_url`, `org_slug`,
   `project_slug`, `api_token`, `webhook_secret`), `config.llm` (`provider`,
   `base_url`, `fast_model`, `reasoning_model`, `api_key`), and
   `config.notification` (`provider`, `webhook_url`). Lightweight triage/routing
   steps use `config.llm.fast_model`; root-cause/patching/verification steps use
   `config.llm.reasoning_model`. `GitOps`, `GitHubPRClient`, observability
   clients, and LLM clients accept `ResolvedProjectConfig`.
4. **Sandbox boundary.** Sandbox containers and sandbox helper tools receive only
   config-derived values that are safe for execution. They never receive a
   database session, encrypted ciphertext, or GitHub/LLM secrets in their
   environment or command line. Host-side Git and HTTP clients are the only
   components that use resolved tokens.
5. **Secret handling.** Persist secrets only through
   `app.core.security.encrypt_secret` and compute `*_hint` columns with
   `app.core.security.make_secret_hint`. Never log, persist, or return plaintext
   from API endpoints. `GET` endpoints MUST NOT call `decrypt_secret` and MUST
   return `*_hint` only; `PUT`/`PATCH` updates where `is_masked_or_empty(val)`
   is `True` must retain the existing ciphertext and hint rather than overwrite
   them. Decryption failures fail closed.
6. **Webhook verification.** Resolve the project first (from `X-Verifix-Repo`,
   `X-Verifix-Service`, `repo_url` / `service_name` query parameters, payload
   service identifiers, or the first active project) and verify `X-API-Key` or
   HMAC-SHA256 signatures (`Sentry-Hook-Signature`, `X-Verifix-Signature`,
   `X-Hub-Signature-256`) against `config.observability.webhook_secret` in
   constant time. Do not verify against `settings.webhook_api_key` directly.
7. **Schema changes.** Adding or changing an integration field requires updates
   to the relevant spoke/hub model in `app/models/integrations.py`,
   `ResolvedProjectConfig`, the resolver, API schemas, `.env.example`,
   `docker-compose.yml`, `DISCLOSURES.md`, and tests in the same change.
8. **Required test coverage.** Resolver or security changes must cover encryption
   round-trips, `make_secret_hint` / `is_masked_or_empty`, database precedence
   via `repo_url` and `service_name`, per-domain `.env` fallback, `GET` hint-only
   responses without `decrypt_secret`, and mask-preserving `PUT`/`PATCH` updates.

## Phase gate

Phase 1 and Phase 2 are implemented. Phase 3 (LangGraph agents) and Phase 4
(Next.js UI) require explicit human approval before work starts. Do not commit,
amend, push, or open pull requests unless the human asks.

## Verification commands

```bash
cd backend
uv sync --python 3.12
uv run ruff check app tests
uv run mypy app tests
uv run pytest -m "not integration"
uv run pytest -m integration
```
