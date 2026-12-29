"""Run the remediation graph for one persisted incident."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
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
from app.integrations.sentry_app import sentry_token_provider
from app.models import Incident, Project, RemediationRun, Workspace, utcnow
from app.orchestrator.checkpointer import incident_state_serde
from app.orchestrator.events import DurableEventPublisher
from app.orchestrator.graph import AgentNodes, Node, build_default_nodes, build_graph
from app.orchestrator.resume import hydrate_retry_repo, resume_stage, retry_state
from app.orchestrator.state import IncidentState, TraceEventType, make_event
from app.sandbox.builder import SandboxImageBuilder
from app.sandbox.executor import ConfiguredSandboxRunner
from app.sandbox.runner import SandboxResult
from app.tools.git_ops import GitError, GitOps

logger = logging.getLogger(__name__)

LLMFactory = Callable[[LLMRuntime, ResolvedProjectConfig], LLMClient]
_LOCK_PREFIX = "verifix:remediation:"
_STOP_PREFIX = "verifix:remediation:stop:"
_PAUSED_REASON = "Stopped by user; resume to continue."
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
BLOCKING_RUN_STATUSES = ACTIVE_RUN_STATUSES | {"awaiting_approval", "paused"}
TERMINAL_RUN_STATUSES = frozenset(
    {"awaiting_approval", "resolved", "escalated", "failed", "interrupted"}
)
INTERRUPT_ON_RESTART_STATUSES = ACTIVE_RUN_STATUSES - {"queued"}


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
        artifact_paths: Sequence[str] = (),
    ) -> SandboxResult:
        return await asyncio.to_thread(
            self._runner.run,
            workspace,
            command,
            timeout_seconds,
            labels,
            include_node_modules,
            artifact_paths,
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
        self._stop_events: dict[str, asyncio.Event] = {}

    def close(self) -> None:
        return None

    async def _initial_pr_mode(
        self, session: Any, incident: Incident
    ) -> Literal["real", "simulated"]:
        if self._settings.demo_open_real_pr or incident.workspace_id is None:
            return "real"
        workspace = await session.get(Workspace, incident.workspace_id)
        return "simulated" if workspace is not None and workspace.is_demo else "real"

    async def enqueue_run(self, incident_id: str) -> tuple[str | None, bool]:
        """Return ``(run_id, created)``, reusing any blocking run for the incident."""
        with bind_log_context(incident_id=incident_id, component="remediation"):
            async with self._enqueue_lock, self._session_factory() as session:
                incident = await session.scalar(
                    select(Incident).where(Incident.incident_id == incident_id).with_for_update()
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
                run = _new_run(
                    incident_id,
                    incident.workspace_id,
                    pr_mode=await self._initial_pr_mode(session, incident),
                )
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

    async def run(
        self,
        incident_id: str,
        run_id: str | None = None,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> RemediationResult:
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
                extra={"event": "remediation.started", "resume": resume, "restart": restart},
            )
            return await self._run_with_lock(incident_id, run_id, resume=resume, restart=restart)

    async def _run_with_lock(
        self,
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> RemediationResult:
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
            return await self._run_locked(incident_id, run_id, resume=resume, restart=restart)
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

    async def is_run_queued(self, run_id: str) -> bool:
        """Whether a run is still waiting to be picked up.

        A queue entry can outlive the run it names: startup reconciliation marks
        a crashed run ``interrupted`` while its stream entry is still pending,
        and a second worker could claim an entry another worker already started.
        Only a run still in ``queued`` should be executed.
        """
        async with self._session_factory() as session:
            status = await session.scalar(
                select(RemediationRun.status).where(RemediationRun.run_id == run_id)
            )
        return status == "queued"

    async def prepare_retry(
        self, incident_id: str, *, mode: str = "failed"
    ) -> tuple[str | None, str]:
        """Reuse a failed run for partial retry, or create a fresh run for full retry."""
        if mode not in {"failed", "full"}:
            return None, "invalid"
        async with self._enqueue_lock, self._session_factory() as session:
            incident = await session.scalar(
                select(Incident).where(Incident.incident_id == incident_id).with_for_update()
            )
            if incident is None:
                return None, "not_found"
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
                return active.run_id, "busy"
            run = await session.scalar(
                select(RemediationRun)
                .where(RemediationRun.incident_id == incident_id)
                .order_by(RemediationRun.created_at.desc())
                .limit(1)
            )
            if run is None:
                return None, "not_found"
            if run.status not in {"escalated", "failed", "interrupted"}:
                return run.run_id, "not_retryable"
            now = utcnow()
            if mode == "full":
                new_run = _new_run(
                    incident_id,
                    incident.workspace_id,
                    pr_mode=await self._initial_pr_mode(session, incident),
                )
                session.add(new_run)
                incident.status = "queued"
                incident.failure_reason = ""
                incident.last_run_id = new_run.run_id
                incident.updated_at = now
                await session.commit()
                return new_run.run_id, "queued"
            run.status = "queued"
            run.failure_reason = ""
            run.pr_url = None
            run.branch_name = None
            run.pr_mode = await self._initial_pr_mode(session, incident)
            run.pr_title = None
            run.pr_body = None
            run.is_draft = False
            run.attempt_count = 0
            run.confidence_score = 0.0
            run.started_at = None
            run.finished_at = None
            run.updated_at = now
            incident.status = "queued"
            incident.failure_reason = ""
            incident.last_run_id = run.run_id
            incident.updated_at = now
            await session.commit()
            return run.run_id, "queued"

    async def prepare_resume(self, incident_id: str) -> tuple[str | None, str]:
        """Requeue a paused run for checkpoint resume without creating a new run."""
        async with self._enqueue_lock, self._session_factory() as session:
            incident = await session.scalar(
                select(Incident).where(Incident.incident_id == incident_id).with_for_update()
            )
            if incident is None:
                return None, "not_found"
            active = await session.scalar(
                select(RemediationRun)
                .where(
                    RemediationRun.incident_id == incident_id,
                    RemediationRun.status.in_(ACTIVE_RUN_STATUSES | {"awaiting_approval"}),
                )
                .order_by(RemediationRun.created_at.desc())
                .limit(1)
            )
            if active is not None:
                return active.run_id, "busy"
            run = await session.scalar(
                select(RemediationRun)
                .where(RemediationRun.incident_id == incident_id)
                .order_by(RemediationRun.created_at.desc())
                .limit(1)
            )
            if run is None:
                return None, "not_found"
            if run.status != "paused":
                return run.run_id, "not_paused"
            now = utcnow()
            run.pr_mode = await self._initial_pr_mode(session, incident)
            run.status = "queued"
            run.failure_reason = ""
            run.finished_at = None
            run.updated_at = now
            incident.status = "queued"
            incident.failure_reason = ""
            incident.last_run_id = run.run_id
            incident.updated_at = now
            await session.commit()
            return run.run_id, "queued"

    async def request_stop(
        self, incident_id: str, run_id: str | None = None
    ) -> tuple[str | None, str]:
        """Signal an active run to pause after its current graph node completes."""
        async with self._session_factory() as session:
            incident = await session.scalar(
                select(Incident).where(Incident.incident_id == incident_id)
            )
            if incident is None:
                return None, "not_found"
            query = select(RemediationRun).where(RemediationRun.incident_id == incident_id)
            if run_id is not None:
                target = await session.scalar(query.where(RemediationRun.run_id == run_id).limit(1))
                if target is None:
                    return None, "not_found"
                if target.status == "paused":
                    return target.run_id, "paused"
                if target.status not in ACTIVE_RUN_STATUSES:
                    return target.run_id, "not_active"
            else:
                target = await session.scalar(
                    query.where(RemediationRun.status.in_(ACTIVE_RUN_STATUSES))
                    .order_by(RemediationRun.created_at.desc())
                    .limit(1)
                )
                if target is None:
                    latest = await session.scalar(
                        query.order_by(RemediationRun.created_at.desc()).limit(1)
                    )
                    if latest is not None and latest.status == "paused":
                        return latest.run_id, "paused"
                    return (latest.run_id if latest else None), "not_active"
        self._stop_events.setdefault(target.run_id, asyncio.Event()).set()
        if self._redis is not None:
            try:
                await self._redis.set(
                    f"{_STOP_PREFIX}{target.run_id}",
                    "1",
                    ex=3600,
                )
            except Exception as exc:  # noqa: BLE001 - local event still stops the run
                logger.warning(
                    "remediation.stop_signal_unavailable",
                    extra={
                        "event": "remediation.stop_signal_unavailable",
                        "error": safe_error(exc),
                    },
                )
        return target.run_id, "stopping"

    async def _run_locked(
        self,
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> RemediationResult:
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

        self._stop_events.setdefault(run_id, asyncio.Event())
        config: ResolvedProjectConfig | None = None
        try:
            if await self._stop_requested(run_id):
                return await self._pause_run(incident_id, run_id, {})
            # Build the repo-aware image first so the resolved config below
            # carries the freshly built tag instead of a stale one.
            await self._ensure_sandbox_image(incident.repo_url)
            async with self._session_factory() as session:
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
                    observability_token_provider=_sentry_token_provider(
                        self._session_factory, config
                    ),
                )
                async def set_stage(status: str) -> None:
                    await self._set_status(incident_id, status, run_id=run_id)

                base_nodes = build_default_nodes(services)
                graph = build_graph(
                    services,
                    checkpointer=self._checkpointer,
                    nodes=AgentNodes(
                        triage=_with_status(base_nodes.triage, "triaging", set_stage),
                        reproduce=_with_status(base_nodes.reproduce, "reproducing", set_stage),
                        patch=_with_status(base_nodes.patch, "patching", set_stage),
                        verify=_with_status(base_nodes.verify, "verifying", set_stage),
                        open_pr=base_nodes.open_pr,
                        escalate=base_nodes.escalate,
                    ),
                )
                retry_values: dict[str, Any] = {}
                retry_from: str | None = None
                if resume and not restart:
                    previous = await self._snapshot_for_thread(graph, run.thread_id)
                    if previous is not None:
                        retry_from = resume_stage(previous)
                        if retry_from is not None and isinstance(previous.values, dict):
                            retry_values = previous.values
                if await self._stop_requested(run_id):
                    return await self._pause_run(incident_id, run_id, retry_values)

                clone_name = f"incident-{incident_id[:12]}-{uuid4().hex[:6]}"
                info = await git.clone(
                    config.repo_url or incident.repo_url,
                    clone_name,
                    base_commit=incident.base_commit,
                    config=config,
                )
                run_pr_mode: Literal["real", "simulated"] = (
                    "simulated" if run.pr_mode == "simulated" else "real"
                )
                initial_state = _initial_state(incident, info.path, run_id, pr_mode=run_pr_mode)
                if retry_from is not None and retry_values:
                    effective_stage = await asyncio.to_thread(
                        hydrate_retry_repo,
                        info.path,
                        retry_values,
                        retry_from,
                        self._settings,
                    )
                    if effective_stage == "triage":
                        retry_from = None
                        retry_values = {}
                    else:
                        if effective_stage != retry_from:
                            await self._publish(
                                incident_id,
                                run_id,
                                "orchestrator",
                                "status",
                                f"Could not restore {retry_from}; retrying from {effective_stage}",
                            )
                        initial_state.update(
                            retry_state(
                                retry_values,
                                stage=effective_stage,
                                repo_path=info.path,
                                run_id=run_id,
                                max_attempts=int(retry_values.get("max_attempts") or 3),
                                pr_mode=run_pr_mode,
                            )
                        )
                        await self._set_status(
                            incident_id,
                            str(initial_state["status"]),
                            run_id=run_id,
                        )
                        await self._publish(
                            incident_id,
                            run_id,
                            "orchestrator",
                            "status",
                            f"Retrying from {effective_stage} using the previous checkpoint",
                        )
                if await self._stop_requested(run_id):
                    return await self._pause_run(incident_id, run_id, retry_values)

                thread_id = run.thread_id
                if resume or restart:
                    thread_id = f"{run_id}-{uuid4().hex[:8]}"
                    async with self._session_factory() as session:
                        await session.execute(
                            update(RemediationRun)
                            .where(RemediationRun.run_id == run_id)
                            .values(thread_id=thread_id, updated_at=utcnow())
                        )
                        await session.commit()
                run_config = {
                    "configurable": {
                        "thread_id": thread_id,
                    }
                }
                stopped = False
                async with contextlib.aclosing(
                    graph.astream(
                        initial_state,
                        config=run_config,
                        stream_mode="updates",
                    )
                ) as stream:
                    async for node_update in stream:
                        await self._persist_update(incident_id, run_id, node_update)
                        if await self._stop_requested(run_id):
                            pending_snapshot = await graph.aget_state(run_config)
                            pending = tuple(getattr(pending_snapshot, "next", ()) or ())
                            if not pending or "escalate" in pending:
                                continue
                            stopped = True
                            break
                snapshot = await graph.aget_state(run_config)
                values = snapshot.values if isinstance(snapshot.values, dict) else {}
                if stopped:
                    return await self._pause_run(incident_id, run_id, values)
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
                    pr_values=_pr_values(values),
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

    async def _snapshot_for_thread(self, graph: Any, thread_id: str) -> Any | None:
        """Return the checkpoint for one thread, if it contains state."""
        try:
            snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        except Exception as exc:  # noqa: BLE001 - fall back to a full run
            logger.warning(
                "remediation.resume_unavailable",
                extra={"event": "remediation.resume_unavailable", "error": safe_error(exc)},
            )
            return None
        values = getattr(snapshot, "values", None)
        return snapshot if isinstance(values, dict) and values else None

    async def _stop_requested(self, run_id: str) -> bool:
        event = self._stop_events.get(run_id)
        if event is not None and event.is_set():
            return True
        if self._redis is not None:
            try:
                if await self._redis.get(f"{_STOP_PREFIX}{run_id}"):
                    self._stop_events.setdefault(run_id, asyncio.Event()).set()
                    return True
            except Exception:  # noqa: BLE001 - local signal remains authoritative
                return False
        return False

    async def _clear_stop_request(self, run_id: str) -> None:
        event = self._stop_events.pop(run_id, None)
        if event is not None:
            event.clear()
        if self._redis is not None:
            try:
                await self._redis.delete(f"{_STOP_PREFIX}{run_id}")
            except Exception:  # noqa: BLE001 - best-effort cleanup
                return

    async def _pause_run(
        self,
        incident_id: str,
        run_id: str,
        values: dict[str, Any],
    ) -> RemediationResult:
        now = utcnow()
        attempt_count = int(values.get("attempt_count", 0))
        confidence = float(values.get("confidence_score", 0.0))
        async with self._session_factory() as session:
            await session.execute(
                update(RemediationRun)
                .where(RemediationRun.run_id == run_id)
                .values(
                    status="paused",
                    failure_reason=_PAUSED_REASON,
                    attempt_count=attempt_count,
                    confidence_score=confidence,
                    pr_url=values.get("pr_url"),
                    branch_name=values.get("branch_name"),
                    finished_at=None,
                    updated_at=now,
                    **_pr_values(values),
                )
            )
            await session.execute(
                update(Incident)
                .where(Incident.incident_id == incident_id)
                .values(
                    status="paused",
                    failure_reason=_PAUSED_REASON,
                    last_run_id=run_id,
                    updated_at=now,
                )
            )
            await session.commit()
        await self._clear_stop_request(run_id)
        await self._publish(
            incident_id,
            run_id,
            "orchestrator",
            "status",
            "Remediation stopped safely; resume to continue.",
        )
        logger.info("remediation.paused", extra={"event": "remediation.paused"})
        return RemediationResult(
            incident_id=incident_id,
            run_id=run_id,
            status="paused",
            attempt_count=attempt_count,
            confidence_score=confidence,
            pr_url=values.get("pr_url"),
            failure_reason=_PAUSED_REASON,
        )

    async def _ensure_sandbox_image(self, repo_url: str) -> None:
        """Refresh and build the project's repo-aware sandbox image when stale."""
        async with self._session_factory() as session:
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
        pr_values: dict[str, Any] | None = None,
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
                    **(pr_values or {}),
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
        await self._clear_stop_request(run_id)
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


def _with_status(
    node: Node,
    status: str,
    set_status: Callable[[str], Awaitable[None]],
) -> Node:
    async def wrapped(state: IncidentState) -> dict[str, Any]:
        await set_status(status)
        return await node(state)

    return wrapped


async def enqueue_remediation_run(service: Any, incident_id: str) -> tuple[str | None, bool]:
    """Enqueue once, falling back to legacy fake services exposing only ``enqueue``."""
    enqueue_run = getattr(service, "enqueue_run", None)
    if callable(enqueue_run):
        run_id, created = await enqueue_run(incident_id)
        return run_id, bool(created)
    run_id = await service.enqueue(incident_id)
    return run_id, run_id is not None


async def prepare_retry_run(
    service: Any,
    incident_id: str,
    *,
    mode: str = "failed",
) -> tuple[str | None, str]:
    """Resolve a retry target, preferring same-run reuse over legacy enqueue."""
    prepare = getattr(service, "prepare_retry", None)
    if callable(prepare):
        return cast(tuple[str | None, str], await prepare(incident_id, mode=mode))
    run_id, created = await enqueue_remediation_run(service, incident_id)
    return run_id, "queued" if created else "busy"


async def prepare_resume_run(service: Any, incident_id: str) -> tuple[str | None, str]:
    prepare = getattr(service, "prepare_resume", None)
    if not callable(prepare):
        return None, "not_supported"
    return cast(tuple[str | None, str], await prepare(incident_id))


async def run_remediation(
    service: Any,
    incident_id: str,
    run_id: str,
    *,
    resume: bool = False,
    restart: bool = False,
) -> Any:
    """Run a queued remediation, tolerating legacy services without new flags."""
    run = service.run
    parameters: set[str] = set()
    if resume or restart:
        try:
            parameters = set(inspect.signature(run).parameters)
        except (TypeError, ValueError):
            parameters = set()
    kwargs: dict[str, Any] = {}
    if resume and "resume" in parameters:
        kwargs["resume"] = True
    if restart and "restart" in parameters:
        kwargs["restart"] = True
    return await run(incident_id, run_id, **kwargs)


def _sentry_token_provider(
    session_factory: SessionFactory,
    config: ResolvedProjectConfig,
) -> Callable[[], Awaitable[str | None]] | None:
    """Build the per-request Sentry token refresher for a Sentry app project."""
    if config.observability.auth_mode != "sentry_app" or config.workspace_id is None:
        return None
    return sentry_token_provider(
        session_factory,
        config.workspace_id,
        installation_uuid=config.observability.installation_uuid,
        org_slug=config.observability.org_slug,
    )


def _pr_values(values: dict[str, Any]) -> dict[str, Any]:
    """The pull-request metadata a graph run persisted for the human gate."""
    return {
        "pr_mode": str(values.get("pr_mode") or "real"),
        "pr_title": values.get("pr_title") or None,
        "pr_body": values.get("pr_body") or None,
        "is_draft": bool(values.get("is_draft", False)),
    }


def _new_run(
    incident_id: str,
    workspace_id: uuid.UUID | None = None,
    *,
    pr_mode: Literal["real", "simulated"] = "real",
) -> RemediationRun:
    run_id = uuid4().hex
    return RemediationRun(
        run_id=run_id,
        incident_id=incident_id,
        workspace_id=workspace_id,
        thread_id=run_id,
        status="queued",
        pr_mode=pr_mode,
    )


async def reconcile_interrupted_runs(session_factory: SessionFactory) -> int:
    """Mark runs left active by a previous process as explicitly interrupted."""
    now = datetime.now(UTC)
    reason = "Backend restarted before remediation finished; retry the incident"
    async with session_factory() as session:
        runs = (
            (
                await session.execute(
                    select(RemediationRun).where(
                        RemediationRun.status.in_(INTERRUPT_ON_RESTART_STATUSES)
                    )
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
                Incident.status.in_(INTERRUPT_ON_RESTART_STATUSES),
            )
            .values(
                status="escalated",
                failure_reason=reason,
                updated_at=now,
            )
        )
        await session.commit()
        return len(run_ids)


def _initial_state(
    incident: Incident,
    repo_path: str,
    run_id: str,
    *,
    pr_mode: Literal["real", "simulated"] = "real",
) -> IncidentState:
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
        "repro_isolated": False,
        "repro_code": None,
        "repro_expected_failure": "",
        "repro_verified": False,
        "sentry_snapshot": _incident_sentry_snapshot(incident),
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
        "baseline_suite": {},
        "baseline_key": "",
        "suite_diff": {},
        "verification_verified": False,
        "test_passed": False,
        "confidence_score": 0.0,
        "confidence_components": {},
        "test_diff": None,
        "pr_url": None,
        "pr_mode": pr_mode,
        "pr_title": "",
        "pr_body": "",
        "is_draft": False,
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


def _incident_sentry_snapshot(incident: Incident) -> dict[str, Any]:
    """The Sentry baseline snapshot stored with the incident, if any."""
    payload = incident.scrubbed_payload
    if not isinstance(payload, dict):
        return {}
    snapshot = payload.get("sentry_snapshot")
    return snapshot if isinstance(snapshot, dict) else {}
