"""Human-in-the-loop approval or rejection of a proposed remediation."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.auth import get_current_tenant
from app.core.config_resolver import ConfigResolutionError, resolve_project_config
from app.core.notifications import dispatch_notification
from app.core.tenancy import TenantContext, scope_to_workspace
from app.db import get_db_session
from app.models import Incident, RemediationEvent, RemediationRun, utcnow
from app.orchestrator.events import RedisEventPublisher
from app.orchestrator.state import make_event
from app.schemas import HitlDecisionRequest, HitlDecisionResponse
from app.tools.github_pr import GitHubError, GitHubPRClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/incidents", tags=["hitl"])

TenantDep = Annotated[TenantContext, Depends(get_current_tenant)]

Decision = Literal["approved", "rejected"]


@router.post(
    "/{incident_id}/approve",
    response_model=HitlDecisionResponse,
)
async def approve_incident(
    incident_id: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    body: HitlDecisionRequest | None = None,
) -> HitlDecisionResponse:
    return await _decide(
        incident_id,
        request,
        session,
        tenant,
        body or HitlDecisionRequest(),
        decision="approved",
    )


@router.post(
    "/{incident_id}/reject",
    response_model=HitlDecisionResponse,
)
async def reject_incident(
    incident_id: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tenant: TenantDep,
    body: HitlDecisionRequest | None = None,
) -> HitlDecisionResponse:
    return await _decide(
        incident_id,
        request,
        session,
        tenant,
        body or HitlDecisionRequest(),
        decision="rejected",
    )


async def _decide(
    incident_id: str,
    request: Request,
    session: AsyncSession,
    tenant: TenantContext,
    body: HitlDecisionRequest,
    *,
    decision: Decision,
) -> HitlDecisionResponse:
    incident = await session.scalar(
        select(Incident).where(
            Incident.incident_id == incident_id,
            scope_to_workspace(Incident.workspace_id, tenant),
        )
    )
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incident not found",
        )

    run = await _awaiting_run(session, incident_id, body.run_id)
    reason = body.reason.strip()
    pr_closed = False
    close_error = ""

    # A demo workspace never calls GitHub: its PR is a local preview, and a
    # missing GitHub App token must not fail the decision either.
    demo_dry_run = tenant.workspace.is_demo and not request.app.state.settings.demo_open_real_pr
    if decision == "rejected" and run.pr_url and not demo_dry_run:
        pr_closed, close_error = await _close_rejected_pr(
            session, request.app.state.settings, incident, run
        )

    now = utcnow()
    new_status = "resolved" if decision == "approved" else "escalated"
    failure_reason = "" if decision == "approved" else (reason or "Rejected by human reviewer")

    run.status = new_status
    run.finished_at = now
    run.updated_at = now
    run.failure_reason = failure_reason[:8000]
    incident.status = new_status
    incident.failure_reason = failure_reason[:8000]
    incident.updated_at = now

    event = make_event(
        incident_id=incident_id,
        run_id=run.run_id,
        node="hitl",
        event_type="status",
        message=_decision_message(decision, run.pr_url, pr_closed, close_error, run.pr_mode),
        data={
            "decision": decision,
            "reason": reason,
            "pr_url": run.pr_url,
            "pr_mode": run.pr_mode,
            "pr_closed": pr_closed,
            "pr_close_error": close_error,
        },
    )
    session.add(
        RemediationEvent(
            event_id=event.event_id,
            run_id=event.run_id,
            incident_id=event.incident_id,
            workspace_id=incident.workspace_id,
            node=event.node,
            event_type=event.event_type,
            message=event.message,
            attempt=event.attempt,
            duration_ms=event.duration_ms,
            data=event.data,
            timestamp=event.timestamp,
        )
    )
    run.event_count += 1
    await session.commit()

    await RedisEventPublisher(getattr(request.app.state, "redis", None)).emit(event)

    settings = request.app.state.settings
    if settings.enable_notification_integrations:
        try:
            config = await resolve_project_config(
                session,
                incident.repo_url,
                settings,
                service_name=incident.service_name,
                workspace_id=incident.workspace_id,
            )
        except ConfigResolutionError:
            config = None
        await dispatch_notification(
            settings,
            config=config,
            message=_decision_message(decision, run.pr_url, pr_closed, close_error, run.pr_mode),
            event=f"remediation.{new_status}",
        )

    return HitlDecisionResponse(
        incident_id=incident_id,
        run_id=run.run_id,
        decision=decision,
        status=new_status,
        pr_url=run.pr_url,
        pr_mode=run.pr_mode,
        pr_closed=pr_closed,
        message=_decision_message(decision, run.pr_url, pr_closed, close_error, run.pr_mode),
    )


async def _awaiting_run(
    session: AsyncSession,
    incident_id: str,
    run_id: str | None,
) -> RemediationRun:
    stmt = select(RemediationRun).where(RemediationRun.incident_id == incident_id)
    if run_id is not None:
        stmt = stmt.where(RemediationRun.run_id == run_id)
    stmt = stmt.order_by(RemediationRun.created_at.desc()).limit(1).with_for_update()
    run = await session.scalar(stmt)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No remediation run is available for review",
        )
    if run.status != "awaiting_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(f"Remediation run is not awaiting human approval (status={run.status})"),
        )
    return run


async def _close_rejected_pr(
    session: AsyncSession,
    settings: Settings,
    incident: Incident,
    run: RemediationRun,
) -> tuple[bool, str]:
    try:
        config = await resolve_project_config(
            session,
            incident.repo_url,
            settings,
            service_name=incident.service_name,
            workspace_id=incident.workspace_id,
        )
    except ConfigResolutionError as exc:
        logger.warning("Could not resolve config to close PR: %s", exc)
        return False, str(exc)

    if not config.vcs.token:
        return False, "No VCS token is configured"

    client = GitHubPRClient(settings, config)
    try:
        closed = await client.close_pull_request(incident.repo_url, run.pr_url or "")
    except GitHubError as exc:
        logger.warning("Could not close rejected pull request: %s", exc)
        return False, str(exc)
    finally:
        await client.aclose()
    return closed, ""


def _decision_message(
    decision: Decision,
    pr_url: str | None,
    pr_closed: bool,
    close_error: str,
    pr_mode: str = "real",
) -> str:
    if decision == "approved":
        if pr_mode == "simulated":
            return (
                "Human review approved the simulated remediation. No pull "
                "request exists on GitHub; the preview stays local to the demo "
                "workspace."
            )
        return (
            "Human review approved the remediation. The pull request remains "
            "open for review and merge on GitHub."
        )
    if pr_mode == "simulated":
        return "Human review rejected the simulated remediation. No GitHub pull request exists."
    if not pr_url:
        return "Human review rejected the remediation before a pull request opened."
    if pr_closed:
        return "Human review rejected the remediation and closed the pull request."
    if close_error:
        return (
            "Human review rejected the remediation. The pull request could not "
            f"be closed automatically: {close_error}"
        )
    return "Human review rejected the remediation. The pull request remains open."
