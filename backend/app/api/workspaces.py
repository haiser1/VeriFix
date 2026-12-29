"""Idempotent seeding of the isolated Demo Workspace.

One demo workspace per user, holding one demo project and one sample incident
that is already waiting at the human review gate, so the Command Center is
never empty on first load. Nothing here calls GitHub or a sandbox.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import slugify_workspace_name
from app.core.auth import create_session_token, get_current_user, set_session_cookie
from app.db import get_db_session
from app.models import (
    Incident,
    Project,
    RemediationEvent,
    RemediationRun,
    User,
    Workspace,
    WorkspaceMember,
)
from app.orchestrator.state import TraceEventType, make_event
from app.schemas import DemoWorkspaceResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])

DEMO_WORKSPACE_NAME = "Demo Workspace"
DEMO_PROJECT_NAME = "verifix-demo"
DEMO_SERVICE_NAME = "orders-api"
DEMO_REPO_URL = "haiser1/verifix-demo-target"
DEMO_BRANCH_NAME = "fix/demo-promo000"
DEMO_CONFIDENCE = 0.91
# Fingerprint of the seeded demo incident. It identifies the seeded row, so a
# demo workspace seeded by an older release can be repaired in place.
DEMO_FINGERPRINT = "demo-promo-fingerprint"
# The seeded bugs (optional promo, Decimal * float, empty inventory) live at
# this commit of the demo target. Newer commits fixed them, so a demo run
# pinned to HEAD would clone code that no longer has the bug and the
# reproduction test would pass instead of failing. Pinning the commit keeps
# the demo reproducible.
DEMO_BASE_COMMIT = "14d95c496bd1a5be22af03da279a48d40db752b8"

DEMO_PATCH_DIFF = (
    "diff --git a/app/orders.py b/app/orders.py\n"
    "--- a/app/orders.py\n"
    "+++ b/app/orders.py\n"
    "@@ -20,7 +20,7 @@ def create_order(request: OrderDraft) -> OrderResult:\n"
    "     subtotal = sum(item.unit_price_cents * item.quantity for item in request.items)\n"
    "-    promo_code = request.promo[\"code\"]\n"
    "+    promo = request.promo or {}\n"
    "+    promo_code = promo.get(\"code\", \"\")\n"
    "     discount = promo_discount(subtotal, promo_code)\n"
    "     total = subtotal - discount\n"
)

DEMO_PR_BODY = """## VeriFix automated incident fix

| Field | Value |
| --- | --- |
| Incident | `__INCIDENT_ID__` |
| Exception | `TypeError`: 'NoneType' object is not subscriptable |
| Repro verified | yes |
| Tests passed | yes |
| Attempts | 1 |
| Confidence | 0.91 |

### Root cause hypothesis

`request.promo` is optional in the order payload, but `create_order` indexes it
directly, so an order without a promo code raises `TypeError`.

### Reproduction

Regression test `tests/test_repro_promo.py` failed before the patch and passes
after it.

### Patch summary

Default the missing promo mapping to `{}` and read the code with `.get("code", "")`.

### Files changed

- `app/orders.py`
- `tests/test_repro_promo.py`

### Verification

Baseline differential suite: no new regressions, the reproduction test passes.

---

This is a **simulated** preview persisted by the Demo Workspace. No branch and
no pull request were created on GitHub.
"""

_DEMO_PAYLOAD: dict[str, Any] = {
    "action": "created",
    "data": {
        "event": {
            "event_id": "demo0000promo0000000000000000ev",
            "timestamp": "2026-12-17T10:15:30Z",
            "platform": "python",
            "level": "error",
            "culprit": "app/orders.py:create_order",
            "transaction": "POST /api/orders",
            "environment": "production",
            "release": DEMO_SERVICE_NAME + "@1.4.2",
            "exception": {
                "values": [
                    {
                        "type": "TypeError",
                        "value": "'NoneType' object is not subscriptable",
                        "stacktrace": {
                            "frames": [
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
                            ]
                        },
                    }
                ]
            },
            "tags": {"service": DEMO_SERVICE_NAME, "environment": "production"},
            "contexts": {"trace": {"trace_id": "demo0000promo0000000000000000tr"}},
            "request": {"url": "http://orders-api:8001/api/orders", "method": "POST"},
        }
    },
}


@router.post(
    "/demo",
    response_model=DemoWorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_demo_workspace(
    request: Request,
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> JSONResponse:
    """Create (or reuse) the caller's demo workspace and make it active.

    Idempotent: a second call returns the same workspace and project without
    creating a duplicate, and it switches the session to it.
    """
    user_id = user.id
    try:
        workspace, project = await ensure_demo_workspace(session, user_id=user_id)
    except IntegrityError:
        # Two concurrent clicks: the partial unique index rejected the loser.
        await session.rollback()
        existing = await _find_demo_workspace(session, user_id)
        if existing is None:
            raise
        workspace = existing
        found = await _find_demo_project(session, workspace.id)
        if found is None:
            found = await _seed_demo_project(session, workspace)
            await session.commit()
        else:
            await _repair_demo_incident(session, workspace.id)
        project = found

    settings = request.app.state.settings
    body = DemoWorkspaceResponse(
        workspace_id=workspace.id,
        project_id=project.id,
        is_demo=True,
        redirect_to=f"/projects/{project.id}",
    )
    response = JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content=body.model_dump(mode="json"),
    )
    set_session_cookie(
        response,
        create_session_token(user_id, workspace.id, settings),
        settings,
    )
    return response


async def ensure_demo_workspace(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> tuple[Workspace, Project]:
    """Return the caller's demo workspace, creating it and its seed data once."""
    workspace = await _find_demo_workspace(session, user_id)
    if workspace is not None:
        project = await _find_demo_project(session, workspace.id)
        if project is None:
            project = await _seed_demo_project(session, workspace)
            await session.commit()
        else:
            await _repair_demo_incident(session, workspace.id)
        return workspace, project

    workspace = Workspace(
        name=DEMO_WORKSPACE_NAME,
        slug=await _unique_demo_slug(session, user_id),
        plan_tier="free",
        owner_id=user_id,
        is_demo=True,
    )
    session.add(workspace)
    await session.flush()
    session.add(
        WorkspaceMember(workspace_id=workspace.id, user_id=user_id, role="owner")
    )
    project = await _seed_demo_project(session, workspace)
    await session.commit()
    await session.refresh(workspace)
    await session.refresh(project)
    return workspace, project


async def _repair_demo_incident(session: AsyncSession, workspace_id: UUID) -> bool:
    """Point a seeded demo incident at the commit that still has the bug.

    The demo target's default branch has since been fixed, so an incident
    seeded before the pin existed would clone code without the bug and the
    reproduction test would pass instead of failing. The seed runs only once
    per workspace, so the stale pin is repaired here on every access instead
    of in a data migration.
    """
    incident = await session.scalar(
        select(Incident).where(
            Incident.workspace_id == workspace_id,
            Incident.fingerprint == DEMO_FINGERPRINT,
        )
    )
    if incident is None or incident.base_commit == DEMO_BASE_COMMIT:
        return False
    logger.info(
        "demo.incident_base_commit_repaired",
        extra={
            "event": "demo.incident_base_commit_repaired",
            "incident_id": incident.incident_id,
            "previous_base_commit": incident.base_commit,
            "base_commit": DEMO_BASE_COMMIT,
        },
    )
    incident.base_commit = DEMO_BASE_COMMIT
    await session.commit()
    return True


async def _find_demo_workspace(session: AsyncSession, user_id: UUID) -> Workspace | None:
    return await session.scalar(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user_id, Workspace.is_demo.is_(True))
        .order_by(Workspace.created_at.asc(), Workspace.id.asc())
        .limit(1)
    )


async def _find_demo_project(session: AsyncSession, workspace_id: UUID) -> Project | None:
    return await session.scalar(
        select(Project)
        .where(Project.workspace_id == workspace_id, Project.is_demo.is_(True))
        .order_by(Project.created_at.asc(), Project.id.asc())
        .limit(1)
    )


async def _unique_demo_slug(session: AsyncSession, user_id: UUID) -> str:
    base = slugify_workspace_name(f"{DEMO_WORKSPACE_NAME}-{str(user_id)[:8]}")
    candidate = base
    suffix = 1
    while await session.scalar(select(Workspace.id).where(Workspace.slug == candidate)):
        suffix += 1
        candidate = f"{base[:40]}-{suffix}"
    return str(candidate)


async def _seed_demo_project(session: AsyncSession, workspace: Workspace) -> Project:
    """Create the demo project plus one incident already awaiting review."""
    hex_id = workspace.id.hex
    incident_id = f"demo{hex_id[:28]}"
    run_id = f"demo{hex_id[:24]}run"
    pr_title = f"fix: TypeError in incident {incident_id[:8]}"
    pr_body = DEMO_PR_BODY.replace("__INCIDENT_ID__", incident_id)
    events = _demo_events(incident_id, run_id, pr_title, pr_body)
    project = Project(
        workspace_id=workspace.id,
        name=DEMO_PROJECT_NAME,
        repo_url=None,
        default_branch="main",
        service_name=DEMO_SERVICE_NAME,
        branch_prefix="fix/verifix-",
        confidence_threshold=0.85,
        auto_remediate=False,
        is_active=True,
        is_demo=True,
    )
    session.add(project)
    await session.flush()

    now = datetime.now(UTC)
    session.add(
        Incident(
            incident_id=incident_id,
            workspace_id=workspace.id,
            fingerprint=DEMO_FINGERPRINT,
            source="sentry",
            service_name=DEMO_SERVICE_NAME,
            environment="production",
            exception_type="TypeError",
            error_summary="'NoneType' object is not subscriptable",
            stack_trace=(
                "Traceback (most recent call last):\n"
                '  File "app/main.py", line 44, in create_order_endpoint\n'
                "    return orders.create_order(request)\n"
                '  File "app/orders.py", line 23, in create_order\n'
                '    promo_code = request.promo["code"]\n'
                "TypeError: 'NoneType' object is not subscriptable"
            ),
            top_frames=_DEMO_PAYLOAD["data"]["event"]["exception"]["values"][0]["stacktrace"][
                "frames"
            ],
            trace_id="demo0000promo0000000000000000tr",
            repo_url=DEMO_REPO_URL,
            base_commit=DEMO_BASE_COMMIT,
            scrubbed_payload=_DEMO_PAYLOAD,
            occurrence_count=3,
            status="awaiting_approval",
            last_run_id=run_id,
            created_at=now,
            updated_at=now,
            last_seen_at=now,
        )
    )
    session.add(
        RemediationRun(
            run_id=run_id,
            workspace_id=workspace.id,
            incident_id=incident_id,
            thread_id=run_id,
            status="awaiting_approval",
            attempt_count=1,
            confidence_score=DEMO_CONFIDENCE,
            pr_url=None,
            branch_name=DEMO_BRANCH_NAME,
            pr_mode="simulated",
            pr_title=pr_title,
            pr_body=pr_body,
            is_draft=False,
            event_count=len(events),
            created_at=now,
            started_at=now,
            finished_at=now,
            updated_at=now,
        )
    )
    for event in events:
        session.add(
            RemediationEvent(
                event_id=event.event_id,
                workspace_id=workspace.id,
                run_id=event.run_id,
                incident_id=event.incident_id,
                node=event.node,
                event_type=event.event_type,
                message=event.message,
                attempt=event.attempt,
                duration_ms=event.duration_ms,
                data=event.data,
                timestamp=event.timestamp,
            )
        )
    return project


def _demo_events(
    incident_id: str,
    run_id: str,
    pr_title: str,
    pr_body: str,
) -> list[Any]:
    """The seven-stage trace of the seeded sample run."""
    stages: list[tuple[str, TraceEventType, str, int, dict[str, Any]]] = [
        ("ingest", "node_end", "Incident ingested and deduplicated", 0, {}),
        ("triage", "node_end", "Root cause hypothesis: missing promo mapping", 0, {
            "summary": "Missing promo crashes order creation",
            "root_cause": "promo is optional but indexed directly",
            "fix_strategy": "Default the promo mapping and read it with .get()",
            "suspected_files": ["app/orders.py"],
            "confidence": 0.9,
        }),
        ("reproducer", "node_end", "Reproduction test failed before the patch", 0, {
            "repro_script_path": "tests/test_repro_promo.py",
        }),
        ("patcher", "node_end", "Patch applied to app/orders.py", 0, {
            "patch_diff": DEMO_PATCH_DIFF,
            "files_changed": ["app/orders.py"],
            "patch_summary": "Default the missing promo mapping",
            "confidence": DEMO_CONFIDENCE,
        }),
        ("verifier", "node_end", "Baseline differential suite passed", 0, {
            "exit_code": 0,
            "new_failures": [],
            "timed_out": False,
        }),
        ("verifier", "sandbox_output", "pytest: 6 passed, 0 failed", 0, {
            "exit_code": 0,
            "stdout": "6 passed in 1.68s",
        }),
        ("open_pr", "node_end", "Simulated pull request preview ready locally", 0, {
            "pr_mode": "simulated",
            "branch": DEMO_BRANCH_NAME,
            "pr_title": pr_title,
            "pr_body": pr_body,
        }),
    ]
    events: list[Any] = []
    for node, event_type, message, attempt, data in stages:
        event = make_event(
            incident_id=incident_id,
            run_id=run_id,
            node=node,
            event_type=event_type,
            message=message,
            attempt=attempt,
            data=data,
        )
        events.append(event)
    return events
