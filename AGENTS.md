# AGENTS.md — VeriFix Engineering Contract

This file is the mandatory contract for every AI coding agent working on
VeriFix. Read `project_context_for_ai_coding_agents.md` and
`25_day_implementation_plan.md` before changing code. Work phase by phase and
stop for human approval at each phase gate.

## Mandatory hybrid integration rules (Phase 3 and Phase 4)

1. **Single resolution path.** Every agent, background job, or tool that needs
   GitHub, observability, webhook, or LLM settings MUST call
   `app.core.config_resolver.resolve_project_config(db, repo_url, settings)`
   (or `resolve_integration_record(record, settings)` when a record is already
   loaded). Pass `request.app.state.settings` or the injected `Settings` object.
   Do not create a second precedence mechanism.
2. **Database first, `.env` fallback.** Active `ProjectIntegration` values take
   precedence; empty or missing values fall back to environment settings. Preserve
   the `sources` map so callers can report whether a value came from `database`
   or `env`.
3. **No direct credential reads.** Phase 3/4 agent and tool code MUST NOT read
   `settings.github_token`, `settings.default_repo_url`,
   `settings.webhook_api_key`, `settings.observability_*`, or `settings.llm_*`
   directly. Read them from `ResolvedProjectConfig` instead. `GitOps`,
   `GitHubPRClient`, observability clients, and LLM clients accept the resolved
   config.
4. **Sandbox boundary.** Sandbox containers and sandbox helper tools receive only
   config-derived values that are safe for execution. They never receive a
   database session, encrypted ciphertext, or GitHub/LLM secrets in their
   environment or command line. Host-side Git and HTTP clients are the only
   components that use resolved tokens.
5. **Secret handling.** Persist secrets only through
   `app.core.security.encrypt_secret`. Never log, persist, or return plaintext.
   API responses use `mask_secret`; updates with an empty string or a value
   containing the mask character must retain the existing ciphertext rather than
   overwrite it. Decryption failures fail closed.
6. **Webhook verification.** Resolve the project first (from `X-Verifix-Repo`,
   the `repo_url` query parameter, or the first active integration) and compare
   the `X-API-Key` header against the resolved webhook secret in constant time.
   Do not verify against `settings.webhook_api_key` directly.
7. **Schema changes.** Adding or changing an integration field requires updates
   to `ProjectIntegration`, `ResolvedProjectConfig`, the resolver, API schemas,
   `.env.example`, `docker-compose.yml`, `DISCLOSURES.md`, and tests in the same
   change.
8. **Required test coverage.** Resolver or security changes must cover encryption
   round-trips, masking, database precedence, per-field `.env` fallback, API
   masking, and mask-preserving updates.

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
