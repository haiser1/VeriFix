# Phase 3 — Hardening Status and Remaining Limitations

**Status:** Phase 3 hardening is complete for the scripted, current-`HEAD` DoD and
the local unit/integration suites. Live model quality and external Sentry/GitHub
mutation permissions remain operational risks rather than untracked code gaps.

**Last updated:** 2026-12-10

**Scope:** LangGraph orchestrator, triage/reproduction/patch/verification
agents, checkpointing and trace events, sandbox execution and dependency
provisioning, language coverage, PR idempotency, confidence policy, integration
schema migration, and the Phase 3 DoD harness.

## Current status

- Local current-`HEAD` DoD passes:
  `VERIFIX_RUN_DOD=1 VERIFIX_DOD_PR=0 uv run pytest -m dod tests/test_phase3_dod.py -q -s`
  -> `1 passed`.
- The DoD clones `27e24020365af017a9f2471cb6a6c926b1c8eeae` (current remote
  `main`) and now updates both stale bug-encoding tests
  (`tests/test_seeded_bugs.py`, `tests/test_observability.py`).
- The scripted DoD uses a deterministic `FakeLLM` and fake PR client. It verifies
  the graph loop, retry behavior, baseline-aware verification, sandbox
  execution, diff guard, project dependency provisioning, and checkpoint flow,
  but not live model quality or a real push/PR.
- Live DoD PR #2 remains open on `haiser1/verifix-demo-target`; it has not been
  merged. A fresh live-model run still requires human supervision.
- No commit, push, or PR was performed during this hardening pass.

## Resolution summary

| ID | Area | Status | Resolution |
| --- | --- | --- | --- |
| P3-01 | Reproducer | Resolved | Reproduction now requires a matching expected failure and rejects timeouts, exit-0 runs, infrastructure/import/collection failures, wrong exception types, and mismatched expected-failure signatures. |
| P3-02 | Verifier | Resolved | Baseline failures are captured before patching; verification requires the reproduction to pass and no new failures, and allows unchanged baseline failures. |
| P3-03 | Patcher | Resolved | Patch prompts include reproduction code, expected failure, output, prior test diff, and baseline failures. |
| P3-04 | Retry loop | Resolved | Validated test diffs are preserved across attempts; stale tests must be updated deliberately by the patch. |
| P3-05 | LLM client | Resolved | Structured output is retried with a bounded budget, including empty/invalid JSON responses. |
| P3-06 | DoD coverage | Resolved (scripted) | The DoD defaults to current remote `main`; live-model runs remain a manual/non-gating check. |
| P3-07 | Incident API | Resolved | `Incident.failure_reason`, `last_run_id`, durable runs/events, and `GET /incidents/{id}/trace` expose escalation and trace history. |
| P3-08 | Job execution | Resolved | Runs are durable records; startup reconciliation marks interrupted active runs and escalated incidents instead of silently losing work. |
| P3-09 | Requeue/state | Resolved | `RemediationRun` has a distinct thread per attempt, active-run reuse, terminal-run replacement, run history, and retry endpoints. |
| P3-10 | Sandbox deps | Resolved | Project dependencies are resolved from repository manifests and lockfiles (Python requirements/pyproject/Pipfile, Node lockfiles, Go modules) and layered onto the toolchain image, cached by dependency fingerprint; the Python-only import preflight was removed. |
| P3-11 | Language coverage | Resolved (executable smoke) | Node, Go, Rust, and Java have failing-test-to-passing verification integration tests; Swift/Dart remain detection-only and are documented as unsupported execution paths. |
| P3-12 | PR idempotency | Resolved | Deterministic branch reuse plus open-PR lookup and PATCH update prevent duplicate PRs; branch creation is idempotent. |
| P3-13 | Confidence | Resolved (documented) | Confidence components are emitted in traces; the PR body states the score is a heuristic policy signal, not a calibrated probability. |
| P3-14 | Schema/ops | Resolved (migration + runbook) | An idempotent startup migration copies legacy `project_integrations` rows into the hub/spoke schema; upgrade and rotation steps are documented in `README.md`. |

## Detailed resolutions

### P3-01 — Reproduction accepts only the expected failure

`ReproducerAgent` now checks the sandbox output against the incident exception
type and an optional expected-failure signature. Infrastructure failures
(`ModuleNotFoundError`, import/collection errors), timeouts, missing test
failures, and exit-0 runs are rejected as `repro_verified=False` and escalated
with an actionable reason.

**Evidence:** `backend/tests/test_phase3_agents.py` covers missing dependencies,
infrastructure failures, wrong exception types, non-failing tests, unsafe paths,
and Go runtime detection.

### P3-02 — Verification is baseline-aware

`PatcherAgent` records baseline failing test IDs and a normalized output hash
before applying a patch. `VerifierAgent` requires the reproduction test to pass
and rejects new failures, while permitting unchanged pre-existing failures. A
correct fix can therefore update a stale regression test deliberately without
being blocked by unrelated failures.

**Evidence:** `test_verifier_accepts_unchanged_baseline_failures`; the
current-`HEAD` DoD updates `tests/test_seeded_bugs.py` and
`tests/test_observability.py` in the second patch.

### P3-03 — Patch prompt includes reproduction context

The patcher receives the full reproduction code, expected failure, pre-patch
output, baseline failures, and any preserved test diff. It validates application
and test changes separately and preserves test diffs verbatim; a prior
`.strip()` call that corrupted git patches was removed.

**Evidence:** `test_patcher_preserves_test_diff_and_sends_repro_context` requires
“Reproduction test (authoritative)” and “Regression-test updates preserved” in
the second attempt prompt.

### P3-04 — Test updates survive retries

Before each attempt the patcher resets application files but keeps the
reproduction test and validated test diff. The prompt explicitly instructs the
model to update or remove tests that encode the fixed bug. The current-`HEAD`
DoD exercises this by aligning `test_seeded_bugs.py` and `test_observability.py`
with the corrected behavior.

### P3-05 — Invalid structured output is retried

`OpenAICompatibleLLM` retries empty or schema-invalid structured responses with
backoff inside a bounded budget. Exhaustion surfaces as an actionable agent
failure rather than an immediate empty-content crash.

**Evidence:** `test_llm_client_retries_invalid_structured_output` scripts an
invalid response followed by a valid one and asserts two model calls.

### P3-06 — DoD covers current `HEAD`

`DEFAULT_BASE_COMMIT` is now
`27e24020365af017a9f2471cb6a6c926b1c8eeae`. The scripted current-`HEAD` DoD
passes with the real Docker sandbox and a fake PR sink.

**Residual risk:** live hosted-model quality is not deterministic and remains a
manual smoke check, not a gate.

### P3-07 — Durable escalation and trace history

The incident record stores `failure_reason` and `last_run_id`; `RemediationRun`
and `RemediationEvent` persist run status, confidence, PR/branch identity,
attempts, and scrubbed events. `GET /api/v1/incidents/{id}/runs` and
`GET /api/v1/incidents/{id}/trace` expose the history for Phase 4.

### P3-08 — Durable run execution and restart recovery

`RemediationService` creates a durable run before graph execution and updates it
on every node. Startup calls `reconcile_interrupted_runs()`, which marks active
runs `interrupted` and escalates their incidents with a restart reason instead
of leaving them silently stuck.

### P3-09 — Explicit run history and retry contract

Each attempt has a distinct run ID and LangGraph thread ID. `enqueue()` reuses an
active run or creates a new terminal-run replacement; both remediate and retry
endpoints return the queued run and enqueue the background execution. Prior
escalation evidence remains queryable.

### P3-10 — Sandbox dependency provisioning contract

- The sandbox builder reads repository manifests and lockfiles and layers
  project dependencies onto the configured or auto-detected toolchain image.
- Python requirements files are sanitized (editable/local and credential-bearing
  lines are dropped), with pyproject/Pipfile fallback; Node uses its lockfile;
  Go downloads modules during image build.
- Dependency layers are cached by a fingerprint of the manifest and lockfile
  contents, so a dependency change rebuilds and unchanged projects reuse the
  image.
- Sandbox execution remains offline and non-root; installation happens only
  during the image build.
- The Python-only import preflight was removed because declared packages are not
  always importable and it blocked unrelated reproduction tests.

### Repo-aware auto-provisioned sandbox builder

- Creating a `Project` from a GitHub `repo_url` auto-provisions an `auto_repo`
  `SandboxProfile` from the repository tree and manifests (GitHub REST only, no
  full clone).
- Runtime versions resolve from `.go-version`/`toolchain`/`go` directives,
  `.python-version`/`runtime.txt`/`requires-python`, and `.nvmrc`/
  `.node-version`/`engines.node`; the package manager and native OS packages
  come from the same manifests.
- Base images are accepted only when they match the per-ecosystem regex
  allowlist; a dynamic tag that does not exist falls back once to the stable
  base image.
- Images are tagged `verifix-sbx-<project-slug>:<hash>`, labelled
  `managed_by=verifix`, rebuilt when the manifests change, and removed by the
  retention sweep when no profile references them.

**Residual risk:** dependency installation runs with network access during the
image build, so unsupported private registries or native builds still need a
project-provided image. Bun lockfiles are not installed. The legacy sandbox
image remains large (~4.15 GB) and host disk headroom remains an operational
constraint.

### P3-11 — Executable ecosystem coverage

Checked-in fixtures under `backend/tests/fixtures/ecosystems/` exercise Node,
Go, Rust, and Java with a failing test, an application fix, and a passing
re-run inside the sandbox. Go incurs a cold standard-library compile, so the
image prewarms `go build std` and the sandbox `/tmp` mount is executable.

**Remaining limitation:** Swift and Dart are detected but not executed. Maven
and Gradle tooling is installed and their runtime detection is unit-tested, but
there is no offline Maven/Gradle dependency fixture; the Java smoke fixture uses
`javac` via a custom command. Those paths must be vendor-prefetched before
remediation.

### P3-12 — PR idempotency

`GitHubPRClient.create_incident_pr()` first queries open PRs by deterministic
head branch and PATCHes the existing PR title/body instead of creating a
duplicate. `GitOps.create_branch()` falls back to checking out an existing
branch. The PR URL and branch are persisted on the run.

**Evidence:** `test_create_incident_pr_reuses_existing_open_pr` asserts GET then
PATCH for the same head branch.

### P3-13 — Confidence is explicitly heuristic

`verifier._confidence()` returns both the score and its components (base,
verified reproduction, attempt penalty, sensitive-file penalty). The PR body now
includes a “Confidence policy” section stating that the score is a deterministic
heuristic policy signal, not a calibrated probability, and that human approval
is authoritative. No threshold is presented as a statistical guarantee.

### P3-14 — Legacy schema migration and operational runbook

The Alembic revision `0003_legacy_integration_data` runs as part of
`alembic upgrade head` at startup when `RUN_MIGRATIONS_ON_STARTUP=true`. It
reflects the legacy `project_integrations` table, copies each repo into the
hub/spoke schema, preserves Fernet ciphertext, derives recognition hints when
possible, and skips existing repo URLs so it is safe to re-run. The legacy
table is not dropped.

`README.md` documents backup, deployment, verification, secret rotation, and the
Sentry UI step required when the API token lacks integration-mutation
permission.

**Evidence:** `backend/tests/test_migrations.py` migrates a legacy row, verifies
hub/spoke links and decrypted ciphertext, and asserts a second run is a no-op.

## Verification evidence

- `uv run pytest -m "not integration" -q` -> `138 passed, 11 deselected`.
- `uv run pytest -m integration -q` -> `9 passed, 2 skipped, 138 deselected`.
- `VERIFIX_RUN_DOD=1 VERIFIX_DOD_PR=0 uv run pytest -m dod tests/test_phase3_dod.py -q -s`
  -> `1 passed`.
- `uv run ruff check app tests` -> passed.
- `uv run mypy app tests` -> passed (77 source files).
- Sandbox dependency import check: FastAPI, Pydantic, httpx, pytest, `sentry-sdk`
  3.0.2, and uvicorn import successfully in `verifix-fixture-python:latest`.
- Sandbox ecosystem checks: Node 22, Go 1.24.4, Rust/Cargo 1.85.1, and Java 21
  compile and run the fixture test before and after the application fix.

## Remaining operational risks

1. Live hosted-model output quality is not deterministic; the graph still depends
   on bounded retries and human approval.
2. Sentry webhook URL/secret mutation requires the Sentry UI under the current
   token permissions.
3. The sandbox images are large and rebuilding them requires Docker disk headroom;
   language dependencies beyond the demo target must be vendored/prefetched.
4. Swift and Dart are detection-only; Ruby, PHP, Elixir, .NET, C/C++, Maven, and
   Gradle have runtime-detection coverage but no execution fixture and no
   per-ecosystem image.
5. The legacy `project_integrations` table is intentionally retained after
   migration; dropping it is a separate, later cleanup step.
