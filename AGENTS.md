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

## Phase gate

Phase 1 through Phase 4 are implemented. Phase 5 (hardening, deployment, and
submission) requires explicit human approval before work starts. Do not commit,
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
