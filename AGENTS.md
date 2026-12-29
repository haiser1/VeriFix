# AGENTS.md — VeriFix Engineering Contract

This file is the mandatory contract for every AI coding agent working on
VeriFix. Read `project_context_for_ai_coding_agents.md` and
`25_day_implementation_plan.md` before changing code. Work phase by phase and
stop for human approval at each phase gate.

## Mandatory multi-tenant rules (Phase 1 through Phase 4)

1. **Tenant ownership.** `Project`, `Incident`, `VcsIntegration`,
   `ObservabilityIntegration`, `LlmIntegration`, `NotificationIntegration`, and
   the remediation tables use `TenantScopedMixin` (`workspace_id NOT NULL`,
   CASCADE FK to `workspaces.id`). `SandboxProfile.workspace_id` stays nullable:
   `NULL` means a global preset. Do not add tenant columns to users,
   workspaces, memberships, checkpoints, or `alembic_version`.
2. **Request scoping.** Endpoints MUST resolve the caller through
   `get_current_tenant` / `get_current_workspace` (or `get_current_user` for
   account routes). Missing/invalid sessions return 401; requests naming a
   workspace the user is not a member of return 403. Every query and mutation
   for a tenant-owned table MUST filter by the active workspace. Single-tenant
   mode falls back to the system default workspace and must never leak another
   workspace's rows. Global sandbox presets are readable by every workspace but
   only mutable by their owning workspace.
3. **Authentication and connectors.** Session JWTs are HS256 signed with
   `JWT_SECRET_KEY` and carried in the HttpOnly `verifix_session` cookie. The
   token carries the identity and the active tenant as signed claims (`sub` =
   user id, `workspace_id`); the active workspace comes from that claim, and
   `X-Workspace-ID` is only an override that is still validated against
   `workspace_members`. Switching workspace reissues the cookie through
   `POST /api/v1/auth/workspaces/{id}/activate`. GitHub OAuth state and install
   state live in Redis with short TTLs; the OAuth state is also bound to the
   browser with a double-submit cookie, and the GitHub App install state is
   bound to the user who minted it. GitHub App installation tokens are minted
   from an RS256 App JWT, cached in Redis, and never persisted in plaintext.
   Sentry Public Integration access/refresh tokens MUST be stored only as
   Fernet ciphertext, refreshed before expiry under a per-integration lock, and
   never returned by GET endpoints. An installation already linked to another
   workspace MUST NOT be moved. Preserve manual `manual_pat` / `manual_token`
   modes as fallbacks.
4. **Public webhook routing.** Sentry Public Integration webhooks (`installation.uuid`)
   MUST verify the HMAC-SHA256 signature against `settings.sentry_client_secret`
   in constant time, resolve the installation to its workspace, then require an
   active `Project` in that workspace matching the payload's Sentry project
   slug. Unknown installs, mismatched signatures, and unlinked projects fail
   closed (404/401). Do not fall back to the first active project for a tenant
   payload; legacy unauthenticated payloads keep the existing manual path.
5. **Schema migrations.** Alembic owns the schema. Every schema change goes
   into a new revision under `backend/migrations/versions`; the chain is
   applied with `alembic upgrade head` on startup when
   `RUN_MIGRATIONS_ON_STARTUP=true`. Revisions must be idempotent: create
   tables only when missing, add `workspace_id` columns (backfilling legacy
   rows into the default system workspace), add integration indexes, and (on
   PostgreSQL) enforce NOT NULL + FKs. SQLite compatibility uses
   `VARCHAR(32)` for added UUID columns so UUID text is not coerced, and
   SQLite-incompatible server defaults (such as `CURRENT_TIMESTAMP`) must not
   be used on columns added to an existing table. Pre-existing orphan rows are
   handed over to the first signed-in workspace by `_claim_orphan_rows`.
   `backend/app/migrations.py` no longer exists; do not reintroduce
   hand-written schema migration code.
6. **Required multi-tenant coverage.** Changes to auth, connectors, webhooks,
   tenant scoping, or migrations require tests in
   `backend/tests/test_multi_tenant_oauth.py` (or adjacent tenant tests) for
   schema/backfill, login callback/cookie, tampered-token 401, non-member 403,
   workspace activation, GitHub App JWT/cache/install callback, Sentry
   exchange/refresh/webhook routing, and global sandbox read-only visibility.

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
6. **Webhook verification.** For Sentry Public Integration payloads, authenticate
   and route by `installation.uuid` and project slug per the multi-tenant rules
   above. For legacy payloads, resolve the project first (from
   `X-Verifix-Repo`, `X-Verifix-Service`, `repo_url` / `service_name` query
   parameters, payload service identifiers, or the first active project) and
   verify `X-API-Key` or HMAC-SHA256 signatures (`Sentry-Hook-Signature`,
   `X-Verifix-Signature`, `X-Hub-Signature-256`) against
   `config.observability.webhook_secret` in constant time. Do not verify
   against `settings.webhook_api_key` directly.
7. **Schema changes.** Adding or changing an integration field requires updates
   to the relevant spoke/hub model in `app/models/integrations.py`,
   `ResolvedProjectConfig`, the resolver, API schemas, `.env.example`,
   `docker-compose.yml`, `DISCLOSURES.md`, and tests in the same change.
8. **Required test coverage.** Resolver or security changes must cover encryption
   round-trips, `make_secret_hint` / `is_masked_or_empty`, database precedence
   via `repo_url` and `service_name`, per-domain `.env` fallback, `GET` hint-only
   responses without `decrypt_secret`, and mask-preserving `PUT`/`PATCH` updates.
9. **Configurable sandbox profiles.** Resolve sandbox settings only through
   `ResolvedProjectConfig.sandbox` (`config.sandbox`): `profile_id`,
   `generation_mode`, `ecosystem`, `base_image`, `package_manager`, package
   lists, `manifest_files`, `manifest_hash`, `default_test_command`, resource
   limits, `cached_image_tag`, `auto_detect`, and `source`. A linked
   `SandboxProfile` takes precedence (`source = "database"`); an unlinked
   project sets `auto_detect = True` (`source = "auto_detect"`).
   - Reproducer and Verifier agent code MUST execute tests with
     `app.sandbox.runner.run_in_sandbox()` rather than a host shell. Resolve
     images through
     `SandboxImageBuilder.detect_and_build_for_repo(repo_dir, config.sandbox)`.
     A database-backed `cached_image_tag` is the toolchain base; repository
     manifests and lockfiles are layered on top and cached by dependency
     fingerprint.
   - Build configured and project images only through
     `SandboxImageBuilder.build()` so cache checks and per-hash locks are
     preserved. Never invoke `docker build` directly from agents, API routes,
     or tools.
   - Sandbox execution MUST remain offline (`network_mode="none"`), non-root
     (`user="verifix"`), secret-free (`environment={}`), resource-limited, and
     ephemeral with guaranteed `container.remove(force=True)`. Dependency
     installation happens only during image build, never during execution.
     Never pass GitHub, LLM, Sentry, database, or encryption values into a
     sandbox.
10. **Repo-aware sandbox provisioning.** Creating a `Project` from a GitHub
    `repo_url` MUST auto-provision an `auto_repo` `SandboxProfile` through
    `app.sandbox.repo_analyzer.GitHubRepoAnalyzer` (GitHub REST tree and
    contents, no full clone). Runtime versions, the package manager, and native
    OS packages are resolved from the repository's manifests and version files.
    Base images MUST match the per-ecosystem regex allowlist in
    `app.sandbox.ecosystems.BASE_IMAGE_PATTERNS`; a dynamic tag that does not
    exist falls back once to `STABLE_BASE_IMAGES`.
    - `SandboxImageBuilder.build_from_profile()` owns profile image builds,
      the tag-not-found fallback, the deterministic per-project image tag
      (`verifix-sbx-<project-slug>:<hash>`), and the mandatory
      `managed_by=verifix` image labels.
    - `SandboxImageBuilder.ensure_project_sandbox_ready()` MUST run before a
      remediation starts so a changed manifest rebuilds the image first.
    - `SandboxImageBuilder.remove_image_if_unused()` and
      `cleanup_stale_images()` MUST only remove images labelled
      `managed_by=verifix` that no profile references, and MUST tolerate
      `ImageNotFound` and `APIError` (for example a running container).
    - Sandbox containers receive only `app.sandbox.runner.SAFE_RUNTIME_ENV`;
      the GitHub token stays on the host-side HTTP client.

## Demo Workspace rules

1. **Isolation.** The Demo Workspace (`workspaces.is_demo`) is seeded, one per
   owner, and read-only for anything that leaves the workspace. Guard those
   endpoints with `require_real_workspace` (tenant endpoints) or
   `require_real_workspace_pair` (connector install endpoints): connector
   installs, BYOK keys/secrets, sandbox profile mutations, and repo-backed
   project mutations answer `403`.
   Incidents, traces, the seeded scenario injector, and local `approve`/`reject`
   stay open.
2. **Dry-run PR policy.** With `DEMO_OPEN_REAL_PR=false` (the default) a demo
   workspace MUST NOT call any GitHub write API (create ref/branch, commit,
   push, create PR, close PR, delete branch). The PR stage reuses the real
   title/body/draft builder, persists `pr_mode="simulated"` with
   `pr_url=NULL`, and hands the incident to the human review gate. Every GitHub
   write call must be behind `settings.demo_open_real_pr`, including `reject`'s
   close-PR path.
3. **Showcase link.** `DEMO_SHOWCASE_PR_URL` is display-only. Validate it as
   `https://github.com/<owner>/<repo>/pull/<n>` and never store it in
   `pr_url`; expose it as `showcase_pr_url` on simulated responses only.
4. **Queue protection.** The demo queue is single-concurrency: refuse a new
   seeded remediation with `429` while a demo run is `queued`/`running`.
5. **Static replay.** `GET /demo` on the frontend renders a checked-in JSON
   fixture. It must not call the API, read cookies, touch the database, or
   expose sandbox triggers.

## Phase gate

Phase 1 through Phase 4 are implemented. Phase 5 (hardening, deployment, and
submission) requires explicit human approval before work starts. Do not commit,
amend, push, or open pull requests unless the human asks.

## Verification commands

```bash
cd backend
uv sync --python 3.12
uv run ruff check app tests migrations
uv run mypy app tests
uv run pytest -m "not integration"
uv run pytest -m integration
uv run alembic check
```
