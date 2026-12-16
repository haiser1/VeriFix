"""Run the remediation graph for one persisted incident."""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload

from app.agents.common import AgentServices
from app.agents.llm import LLMClient, build_llm
from app.config import LLMRuntime, Settings
from app.core.config_resolver import ResolvedProjectConfig, resolve_project_config
from app.core.logging_config import bind_log_context, safe_error, safe_repo_slug
from app.db import SessionFactory
from app.models import Incident, Project, RemediationRun, utcnow
from app.orchestrator.checkpointer import incident_state_serde
from app.orchestrator.events import DurableEventPublisher
from app.orchestrator.graph import build_graph
from app.orchestrator.state import IncidentState, TraceEventType, make_event
from app.sandbox.builder import SandboxImageBuilder
from app.sandbox.executor import ConfiguredSandboxRunner
from app.sandbox.runner import SandboxResult
from app.tools.git_ops import GitError, GitOps

logger = logging.getLogger(__name__)

LLMFactory = Callable[[LLMRuntime, ResolvedProjectConfig], LLMClient]
_LOCK_PREFIX = "verifix:remediation:"
ACTIVE_RUN_STATUSES = frozenset(
    {
        "queued",
        "running",
        "triaging",
        "reproducing",
        "patching",
        "verifying",
    }
)
BLOCKING_RUN_STATUSES = ACTIVE_RUN_STATUSES | {"awaiting_approval"}
TERMINAL_RUN_STATUSES = frozenset(
    {"awaiting_approval", "resolved", "escalated", "failed", "interrupted"}
)


@dataclass(frozen=True)
class RemediationResult:
    incident_id: str
    status: str
    run_id: str = ""
    attempt_count: int = 0
    confidence_score: float = 0.0
    pr_url: str | None = None
    failure_reason: str = ""


class _AsyncSandboxAdapter:
    """Adapt injected synchronous runners used by legacy tests and DoD checks."""

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    async def run(
        self,
        workspace: str,
        command: list[str],
        timeout_seconds: int | None = None,
        labels: dict[str, str] | None = None,
        include_node_modules: bool = False,
    ) -> SandboxResult:
        return await asyncio.to_thread(
            self._runner.run,
            workspace,
            command,
            timeout_seconds,
            labels,
            include_node_modules,
        )


class RemediationService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        redis: Any | None,
        checkpointer: Any | None = None,
        sandbox_runner: Any | None = None,
        llm_factory: LLMFactory = build_llm,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._redis = redis
        self._checkpointer = checkpointer or InMemorySaver(serde=incident_state_serde())
        self._sandbox = sandbox_runner
        self._llm_factory = llm_factory
        self._publisher = DurableEventPublisher(redis, session_factory)
        self._enqueue_lock = asyncio.Lock()

    def close(self) -> None:
        return None

    async def enqueue_run(self, incident_id: str) -> tuple[str | None, bool]:
        """Return ``(run_id, created)``, reusing any blocking run for the incident."""
        with bind_log_context(incident_id=incident_id, component="remediation"):
            async with self._enqueue_lock, self._session_factory() as session:
                incident = await session.scalar(
                    select(Incident)
                    .where(Incident.incident_id == incident_id)
                    .with_for_update()
                )
                if incident is None:
                    logger.info(
                        "remediation.enqueue_skipped",
                        extra={
                            "event": "remediation.enqueue_skipped",
                            "reason": "incident_not_found",
                        },
                    )
                    return None, False
                active = await session.scalar(
                    select(RemediationRun)
                    .where(
                        RemediationRun.incident_id == incident_id,
                        RemediationRun.status.in_(BLOCKING_RUN_STATUSES),
                    )
                    .order_by(RemediationRun.created_at.desc())
                    .limit(1)
                )
                if active is not None:
                    logger.info(
                        "remediation.already_active",
                        extra={
                            "event": "remediation.already_active",
                            "run_id": active.run_id,
                            "status": active.status,
                        },
                    )
                    return active.run_id, False
                run = _new_run(incident_id, incident.workspace_id)
                session.add(run)
                incident.last_run_id = run.run_id
                await session.commit()
                logger.info(
                    "remediation.enqueued",
                    extra={"event": "remediation.enqueued", "run_id": run.run_id},
                )
                return run.run_id, True

    async def enqueue(self, incident_id: str) -> str | None:
        """Create a durable run unless another run is still active."""
        run_id, _ = await self.enqueue_run(incident_id)
        return run_id

    async def run(self, incident_id: str, run_id: str | None = None) -> RemediationResult:
        if run_id is None:
            run_id, created = await self.enqueue_run(incident_id)
            if run_id is None:
                return RemediationResult(
                    incident_id=incident_id,
                    status="not_found",
                    failure_reason="Incident not found",
                )
            if not created:
                return RemediationResult(
                    incident_id=incident_id,
                    run_id=run_id,
                    status="busy",
                    failure_reason="Remediation is already running",
                )
        with bind_log_context(
            incident_id=incident_id,
            run_id=run_id,
            component="remediation",
        ):
            logger.info(
                "remediation.started",
                extra={"event": "remediation.started"},
            )
            return await self._run_with_lock(incident_id, run_id)

    async def _run_with_lock(self, incident_id: str, run_id: str) -> RemediationResult:
        lock_key = f"{_LOCK_PREFIX}{incident_id}"
        lock_acquired = False
        if self._redis is not None:
            try:
                lock_acquired = bool(await self._redis.set(lock_key, run_id, nx=True, ex=3600))
            except Exception as exc:  # noqa: BLE001 - Redis is not the source of truth
                logger.warning(
                    "remediation.lock_unavailable",
                    extra={"event": "remediation.lock_unavailable", "error": safe_error(exc)},
                )
                lock_acquired = True
            if not lock_acquired:
                logger.warning(
                    "remediation.busy",
                    extra={"event": "remediation.busy"},
                )
                return RemediationResult(
                    incident_id=incident_id,
                    run_id=run_id,
                    status="busy",
                    failure_reason="Remediation is already running",
                )
        try:
            return await self._run_locked(incident_id, run_id)
        finally:
            if lock_acquired and self._redis is not None:
                try:
                    await self._redis.delete(lock_key)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "remediation.lock_release_failed",
                        extra={
                            "event": "remediation.lock_release_failed",
                            "error": safe_error(exc),
                        },
                    )

    async def _run_locked(self, incident_id: str, run_id: str) -> RemediationResult:
        incident, run = await self._load_records(incident_id, run_id)
        if incident is None:
            logger.warning(
                "remediation.record_missing",
                extra={"event": "remediation.record_missing", "record": "incident"},
            )
            return RemediationResult(
                incident_id=incident_id,
                run_id=run_id,
                status="not_found",
                failure_reason="Incident not found",
            )
        if run is None:
            logger.warning(
                "remediation.record_missing",
                extra={"event": "remediation.record_missing", "record": "run"},
            )
            return RemediationResult(
                incident_id=incident_id,
                run_id=run_id,
                status="not_found",
                failure_reason="Remediation run not found",
            )

        config: ResolvedProjectConfig | None = None
        try:
            async with self._session_factory() as session:
                # Build the repo-aware image first so the resolved config below
                # carries the freshly built tag instead of a stale one.
                await self._ensure_sandbox_image(session, incident.repo_url)
                config = await resolve_project_config(
                    session,
                    incident.repo_url,
                    self._settings,
                    workspace_id=incident.workspace_id,
                )
            logger.info(
                "remediation.config_resolved",
                extra={
                    "event": "remediation.config_resolved",
                    "repo": safe_repo_slug(config.repo_url),
                    "sandbox_source": config.sandbox.source,
                },
            )
            await self._set_status(incident_id, "triaging", run_id=run_id)
            llm = self._llm_factory(LLMRuntime.from_settings(self._settings), config)
            await self._publish(
                incident_id,
                run_id,
                "orchestrator",
                "status",
                "Remediation graph started",
            )
            git = GitOps(self._settings)
            clone_name = f"incident-{incident_id[:12]}-{uuid4().hex[:6]}"
            info = await git.clone(
                config.repo_url or incident.repo_url,
                clone_name,
                base_commit=incident.base_commit,
                config=config,
            )
            created: ConfiguredSandboxRunner | None = None
            sandbox = self._sandbox
            try:
                if sandbox is None:
                    created = ConfiguredSandboxRunner(self._settings, config.sandbox)
                    sandbox = created
                elif not inspect.iscoroutinefunction(getattr(sandbox, "run", None)):
                    sandbox = _AsyncSandboxAdapter(sandbox)
                services = AgentServices(
                    settings=self._settings,
                    config=config,
                    llm=llm,
                    publisher=self._publisher,
                    git=git,
                    sandbox=sandbox,
                )
                initial_state = _initial_state(incident, info.path, run_id)
                graph = build_graph(services, checkpointer=self._checkpointer)
                run_config = {
                    "configurable": {
                        "thread_id": run.thread_id,
                    }
                }
                async for node_update in graph.astream(
                    initial_state,
                    config=run_config,
                    stream_mode="updates",
                ):
                    await self._persist_update(incident_id, run_id, node_update)
                snapshot = await graph.aget_state(run_config)
                values = snapshot.values if isinstance(snapshot.values, dict) else {}
                status = str(values.get("status") or "escalated")
                await self._finish_run(
                    incident_id=incident_id,
                    run_id=run_id,
                    status=status,
                    attempt_count=int(values.get("attempt_count", 0)),
                    confidence_score=float(values.get("confidence_score", 0.0)),
                    pr_url=values.get("pr_url"),
                    branch_name=values.get("branch_name"),
                    failure_reason=str(values.get("failure_reason", "")),
                )
                return RemediationResult(
                    incident_id=incident_id,
                    run_id=run_id,
                    status=status,
                    attempt_count=int(values.get("attempt_count", 0)),
                    confidence_score=float(values.get("confidence_score", 0.0)),
                    pr_url=values.get("pr_url"),
                    failure_reason=str(values.get("failure_reason", "")),
                )
            finally:
                if created is not None:
                    created.close()
                await llm.aclose()
        except GitError as exc:
            logger.error(
                "remediation.git_failed",
                extra={"event": "remediation.git_failed", "error": safe_error(exc)},
                exc_info=exc,
            )
            return await self._fail(incident_id, run_id, f"Repository preparation failed: {exc}")
        except Exception as exc:  # noqa: BLE001 - background jobs must not crash the app
            logger.exception(
                "remediation.failed",
                extra={"event": "remediation.failed", "error": safe_error(exc)},
            )
            return await self._fail(incident_id, run_id, f"Remediation failed: {exc}")

    async def _load_records(
        self, incident_id: str, run_id: str
    ) -> tuple[Incident | None, RemediationRun | None]:
        async with self._session_factory() as session:
            incident = await session.get(Incident, incident_id)
            run = await session.get(RemediationRun, run_id)
            return incident, run

    async def _ensure_sandbox_image(self, session: Any, repo_url: str) -> None:
        """Refresh and build the project's repo-aware sandbox image when stale."""
        project = await session.scalar(
            select(Project)
            .where(Project.repo_url == repo_url)
            .options(selectinload(Project.sandbox_profile))
            .limit(1)
        )
        if project is None:
            return
        profile = project.sandbox_profile
        if profile is None or not profile.is_repo_detected:
            return
        builder = SandboxImageBuilder()
        try:
            await builder.ensure_project_sandbox_ready(
                session, project, settings=self._settings
            )
        finally:
            builder.close()

    async def _persist_update(self, incident_id: str, run_id: str, update_payload: Any) -> None:
        if not isinstance(update_payload, dict):
            return
        for partial in update_payload.values():
            if isinstance(partial, dict) and isinstance(partial.get("status"), str):
                await self._set_status(incident_id, str(partial["status"]), run_id=run_id)

    async def _set_status(
        self, incident_id: str, status: str, *, run_id: str | None = None
    ) -> None:
        now = utcnow()
        values: dict[str, Any] = {"status": status[:32], "updated_at": now}
        if status in {"triaging", "reproducing", "patching", "verifying"}:
            values["failure_reason"] = ""
        async with self._session_factory() as session:
            await session.execute(
                update(Incident).where(Incident.incident_id == incident_id).values(**values)
            )
            if run_id is not None:
                run_values: dict[str, Any] = {
                    "status": status[:32],
                    "updated_at": now,
                }
                if status != "queued":
                    run_values["started_at"] = func.coalesce(RemediationRun.started_at, now)
                    run_values["finished_at"] = None
                if status in TERMINAL_RUN_STATUSES:
                    run_values["finished_at"] = now
                await session.execute(
                    update(RemediationRun)
                    .where(RemediationRun.run_id == run_id)
                    .values(**run_values)
                )
            await session.commit()

    async def _finish_run(
        self,
        *,
        incident_id: str,
        run_id: str,
        status: str,
        attempt_count: int,
        confidence_score: float,
        pr_url: str | None,
        branch_name: str | None,
        failure_reason: str,
    ) -> None:
        now = utcnow()
        async with self._session_factory() as session:
            await session.execute(
                update(RemediationRun)
                .where(RemediationRun.run_id == run_id)
                .values(
                    status=status[:32],
                    attempt_count=attempt_count,
                    confidence_score=confidence_score,
                    pr_url=pr_url,
                    branch_name=branch_name,
                    failure_reason=failure_reason[:8000],
                    finished_at=now,
                    updated_at=now,
                )
            )
            await session.execute(
                update(Incident)
                .where(Incident.incident_id == incident_id)
                .values(
                    status=status[:32],
                    failure_reason=failure_reason[:8000],
                    last_run_id=run_id,
                    updated_at=now,
                )
            )
            await session.commit()
        logger.info(
            "remediation.finished",
            extra={
                "event": "remediation.finished",
                "status": status,
                "attempt_count": attempt_count,
                "confidence_score": confidence_score,
                "pr_url": pr_url,
                "failure_reason": safe_error(failure_reason) or None,
            },
        )

    async def _fail(self, incident_id: str, run_id: str, reason: str) -> RemediationResult:
        logger.error(
            "remediation.escalated",
            extra={"event": "remediation.escalated", "failure_reason": safe_error(reason)},
        )
        await self._finish_run(
            incident_id=incident_id,
            run_id=run_id,
            status="escalated",
            attempt_count=0,
            confidence_score=0.0,
            pr_url=None,
            branch_name=None,
            failure_reason=reason,
        )
        await self._publish(incident_id, run_id, "orchestrator", "error", reason)
        return RemediationResult(
            incident_id=incident_id,
            run_id=run_id,
            status="escalated",
            failure_reason=reason,
        )

    async def _publish(
        self,
        incident_id: str,
        run_id: str,
        node: str,
        event_type: TraceEventType,
        message: str,
    ) -> None:
        event = make_event(
            incident_id=incident_id,
            run_id=run_id,
            node=node,
            event_type=event_type,
            message=message,
        )
        await self._publisher.emit(event)


async def enqueue_remediation_run(service: Any, incident_id: str) -> tuple[str | None, bool]:
    """Enqueue once, falling back to legacy fake services exposing only ``enqueue``."""
    enqueue_run = getattr(service, "enqueue_run", None)
    if callable(enqueue_run):
        run_id, created = await enqueue_run(incident_id)
        return run_id, bool(created)
    run_id = await service.enqueue(incident_id)
    return run_id, run_id is not None


def _new_run(incident_id: str, workspace_id: uuid.UUID | None = None) -> RemediationRun:
    run_id = uuid4().hex
    return RemediationRun(
        run_id=run_id,
        incident_id=incident_id,
        workspace_id=workspace_id,
        thread_id=run_id,
        status="queued",
    )


async def reconcile_interrupted_runs(session_factory: SessionFactory) -> int:
    """Mark runs left active by a previous process as explicitly interrupted."""
    now = datetime.now(UTC)
    reason = "Backend restarted before remediation finished; retry the incident"
    async with session_factory() as session:
        runs = (
            (
                await session.execute(
                    select(RemediationRun).where(RemediationRun.status.in_(ACTIVE_RUN_STATUSES))
                )
            )
            .scalars()
            .all()
        )
        if not runs:
            return 0
        run_ids = [run.run_id for run in runs]
        incident_ids = sorted({run.incident_id for run in runs})
        await session.execute(
            update(RemediationRun)
            .where(RemediationRun.run_id.in_(run_ids))
            .values(
                status="interrupted",
                failure_reason=reason,
                finished_at=now,
                updated_at=now,
            )
        )
        await session.execute(
            update(Incident)
            .where(
                Incident.incident_id.in_(incident_ids),
                Incident.status.in_(ACTIVE_RUN_STATUSES),
            )
            .values(
                status="escalated",
                failure_reason=reason,
                updated_at=now,
            )
        )
        await session.commit()
        return len(run_ids)


def _initial_state(incident: Incident, repo_path: str, run_id: str) -> IncidentState:
    frames = incident.top_frames if isinstance(incident.top_frames, list) else []
    suspected = []
    for frame in frames:
        if isinstance(frame, dict) and isinstance(frame.get("filename"), str):
            filename = frame["filename"]
            if filename not in suspected:
                suspected.append(filename)
    return {
        "incident_id": incident.incident_id,
        "run_id": run_id,
        "fingerprint": incident.fingerprint,
        "repo_url": incident.repo_url,
        "base_commit": incident.base_commit,
        "trace_id": incident.trace_id,
        "exception_type": incident.exception_type,
        "error_summary": incident.error_summary,
        "suspected_files": suspected[:5],
        "root_cause_hypothesis": {},
        "repro_script_path": None,
        "repro_code": None,
        "repro_expected_failure": "",
        "repro_verified": False,
        "patch_diff": None,
        "attempt_count": 0,
        "max_attempts": 3,
        "last_stderr": "",
        "last_error_hash": "",
        "baseline_captured": False,
        "baseline_exit_code": None,
        "baseline_failed_tests": [],
        "baseline_output_hash": "",
        "baseline_stdout": "",
        "baseline_stderr": "",
        "test_passed": False,
        "confidence_score": 0.0,
        "confidence_components": {},
        "test_diff": None,
        "pr_url": None,
        "status": "triaging",
        "trace_events": [],
        "stack_trace": incident.stack_trace,
        "top_frames": frames,
        "repo_path": repo_path,
        "branch_name": "",
        "files_changed": [],
        "patch_summary": "",
        "verification_summary": "",
        "failure_reason": "",
        "repro_stdout": "",
        "repro_stderr": "",
        "verification_stdout": "",
        "verification_stderr": "",
    }
