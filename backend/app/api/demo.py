"""Guarded demo trigger for the seeded orders-api scenarios."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.workspaces import DEMO_BASE_COMMIT, DEMO_REPO_URL
from app.core.auth import get_current_tenant
from app.core.config_resolver import (
    ConfigResolutionError,
    ResolvedProjectConfig,
    resolve_project_config,
    resolve_project_record,
)
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import get_db_session
from app.ingestion.parsers import PayloadParseError
from app.ingestion.service import process_ingest
from app.models import Project, RemediationRun
from app.orchestrator.queue import enqueue_run_for_worker
from app.orchestrator.service import ACTIVE_RUN_STATUSES, enqueue_remediation_run
from app.schemas import DemoSimulationRequest, DemoSimulationResponse

router = APIRouter(prefix="/demo", tags=["demo"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]

Scenario = Literal["promo", "fx", "inventory"]


@router.post(
    "/simulate",
    response_model=DemoSimulationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def simulate_demo_incident(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    body: DemoSimulationRequest,
    tenant: TenantDep,
) -> DemoSimulationResponse:
    settings = request.app.state.settings
    if not settings.enable_demo_endpoints:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo endpoints are disabled",
        )

    service = getattr(request.app.state, "remediation_service", None)
    if body.auto_start and service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation engine is not initialized",
        )
    if body.auto_start and tenant.workspace.is_demo:
        await _guard_demo_queue(session, tenant)

    project: Project | None = None
    repo_url: str | None = body.repo_url or settings.default_repo_url
    service_name: str | None = body.service_name
    if body.project_id is not None:
        project = await session.scalar(
            select(Project)
            .where(
                Project.id == body.project_id,
                scope_to_workspace(Project.workspace_id, tenant),
            )
            .options(
                selectinload(Project.vcs_integration),
                selectinload(Project.observability_integration),
                selectinload(Project.llm_integration),
                selectinload(Project.notification_integration),
                selectinload(Project.sandbox_profile),
            )
        )
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
            )
        service_name = project.service_name or project.name
    elif not repo_url and not service_name:
        project = await session.scalar(
            select(Project)
            .where(
                Project.is_active.is_(True),
                scope_to_workspace(Project.workspace_id, tenant),
            )
            .options(
                selectinload(Project.vcs_integration),
                selectinload(Project.observability_integration),
                selectinload(Project.llm_integration),
                selectinload(Project.notification_integration),
                selectinload(Project.sandbox_profile),
            )
            .order_by(Project.created_at.desc())
            .limit(1)
        )
        if project is not None:
            repo_url = project.repo_url
            service_name = project.service_name or project.name

    try:
        if project is not None:
            config: ResolvedProjectConfig = await resolve_project_record(
                project,
                settings,
                db=session,
                redis=request.app.state.redis,
            )
        else:
            config = await resolve_project_config(
                session,
                repo_url,
                settings,
                service_name=service_name,
                workspace_id=tenant.workspace_id,
            )
    except ConfigResolutionError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc
    if not config.repo_url and tenant.workspace.is_demo:
        # The demo workspace has no GitHub App installation; it runs the
        # bundled demo service through the environment fallback.
        config = config.model_copy(update={"repo_url": DEMO_REPO_URL})
    if not config.repo_url:
        raise HTTPException(
            status_code=422,
            detail="No repository configured for demo simulation",
        )

    payload = build_demo_payload(
        body.scenario,
        service_name=service_name or "orders-api",
        environment=body.environment,
    )
    try:
        outcome = await process_ingest(
            session=session,
            redis=request.app.state.redis,
            settings=settings,
            payload=payload,
            project_config=config,
            base_commit=DEMO_BASE_COMMIT,
        )
    except PayloadParseError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    run_id: str | None = None
    created = False
    if body.auto_start:
        assert service is not None
        run_id, created = await enqueue_remediation_run(service, outcome.incident_id)
        if run_id is not None and created:
            await enqueue_run_for_worker(request, outcome.incident_id, run_id)

    queued = run_id is not None
    return DemoSimulationResponse(
        incident_id=outcome.incident_id,
        fingerprint=outcome.fingerprint,
        ingest_status=outcome.status,
        occurrence_count=outcome.occurrence_count,
        run_id=run_id,
        status="queued" if queued else "ingested",
        message=(
            "Demo incident accepted; remediation queued."
            if outcome.status == "accepted" and created
            else "Demo incident accepted; remediation is already active."
            if outcome.status == "accepted" and queued
            else "Demo incident accepted."
            if outcome.status == "accepted"
            else "Existing demo incident updated; a new remediation run was queued."
            if created
            else "Existing demo incident updated; remediation is already active."
            if queued
            else "Existing demo incident updated."
        ),
    )


DEMO_QUEUE_BUSY_DETAIL = (
    "A demo remediation is already queued or running in this workspace. Wait "
    "for it to reach the review gate before injecting another scenario."
)


async def _guard_demo_queue(session: AsyncSession, tenant: TenantContext) -> None:
    """Protect the single-concurrency demo queue (MAX_CONCURRENT_REMEDIATIONS=1)."""
    active = await session.scalar(
        select(func.count())
        .select_from(RemediationRun)
        .where(
            RemediationRun.workspace_id == tenant.workspace_id,
            RemediationRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    )
    if int(active or 0) > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=DEMO_QUEUE_BUSY_DETAIL,
        )


def build_demo_payload(
    scenario: Scenario,
    *,
    service_name: str = "orders-api",
    environment: str = "production",
) -> dict[str, Any]:
    exception_type, message, transaction, frames = _SCENARIOS[scenario]
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return {
        "action": "created",
        "data": {
            "event": {
                "event_id": uuid4().hex,
                "timestamp": now,
                "platform": "python",
                "level": "error",
                "culprit": f"{frames[-1]['filename']}:{frames[-1]['function']}",
                "transaction": transaction,
                "environment": environment,
                "release": "orders-api@1.4.2",
                "exception": {
                    "values": [
                        {
                            "type": exception_type,
                            "value": message,
                            "stacktrace": {"frames": frames},
                        }
                    ]
                },
                "tags": {
                    "service": service_name,
                    "environment": environment,
                    "verifix_demo": "true",
                },
                "contexts": {
                    "trace": {
                        "trace_id": uuid4().hex,
                        "span_id": uuid4().hex[:16],
                    }
                },
                "request": {
                    "url": f"http://orders-api:8001{transaction.split(' ', 1)[-1]}",
                    "method": transaction.split(" ", 1)[0],
                },
            }
        },
    }


_SCENARIOS: dict[Scenario, tuple[str, str, str, list[dict[str, Any]]]] = {
    "promo": (
        "TypeError",
        "'NoneType' object is not subscriptable",
        "POST /api/orders",
        [
            {
                "filename": "app/main.py",
                "function": "create_order_endpoint",
                "lineno": 44,
                "in_app": True,
                "context_line": "return orders.create_order(request)",
            },
            {
                "filename": "app/orders.py",
                "function": "create_order",
                "lineno": 23,
                "in_app": True,
                "context_line": 'promo_code = request.promo["code"]',
            },
        ],
    ),
    "fx": (
        "TypeError",
        "unsupported operand type(s) for *: 'decimal.Decimal' and 'float'",
        "GET /api/orders/{order_id}/total",
        [
            {
                "filename": "app/main.py",
                "function": "order_total_endpoint",
                "lineno": 49,
                "in_app": True,
                "context_line": ("return orders.get_order_total(order_id, currency)"),
            },
            {
                "filename": "app/orders.py",
                "function": "get_order_total",
                "lineno": 47,
                "in_app": True,
                "context_line": ('converted = convert_total(int(order["total_cents"]), currency)'),
            },
            {
                "filename": "app/billing.py",
                "function": "convert_total",
                "lineno": 28,
                "in_app": True,
                "context_line": (
                    'amount = amount * (1 - rates["regional_discount"]) * rates["rate"]'
                ),
            },
        ],
    ),
    "inventory": (
        "IndexError",
        "list index out of range",
        "POST /api/inventory/check",
        [
            {
                "filename": "app/main.py",
                "function": "inventory_check_endpoint",
                "lineno": 54,
                "in_app": True,
                "context_line": "return inventory.check_inventory(request.items)",
            },
            {
                "filename": "app/inventory.py",
                "function": "check_inventory",
                "lineno": 11,
                "in_app": True,
                "context_line": "primary = items[0]",
            },
        ],
    ),
}
