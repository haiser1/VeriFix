"""Ingestion orchestration: scrub -> parse -> fingerprint -> dedup -> persist."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig
from app.core.tenancy import ensure_system_tenant
from app.ingestion.deduplicator import Deduplicator, compute_fingerprint
from app.ingestion.parsers import PayloadParseError, parse_payload
from app.ingestion.scrubber import scrub_json
from app.models import Incident, utcnow
from app.schemas import IncidentDraft

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestOutcome:
    status: Literal["accepted", "duplicate"]
    incident_id: str
    fingerprint: str
    occurrence_count: int


async def _find_by_fingerprint(
    session: AsyncSession,
    fingerprint: str,
    workspace_id: UUID | None,
) -> Incident | None:
    """Find the incident with this fingerprint inside the caller's workspace.

    The fingerprint is unique per workspace, not globally: two tenants can
    report the same bug and must not share one incident.
    """
    result = await session.execute(
        select(Incident).where(
            Incident.fingerprint == fingerprint,
            Incident.workspace_id == workspace_id,
        )
    )
    return result.scalar_one_or_none()


async def _increment_occurrence(session: AsyncSession, incident_id: str) -> int | None:
    now = utcnow()
    result = await session.execute(
        update(Incident)
        .where(Incident.incident_id == incident_id)
        .values(
            occurrence_count=Incident.occurrence_count + 1,
            updated_at=now,
            last_seen_at=now,
        )
        .returning(Incident.occurrence_count)
    )
    count = result.scalar_one_or_none()
    await session.commit()
    return int(count) if count is not None else None


async def _bind_safe(dedup: Deduplicator, fingerprint: str, incident_id: str) -> None:
    try:
        await dedup.bind(fingerprint, incident_id)
    except Exception as exc:  # noqa: BLE001 - Redis outage must not drop incidents
        logger.warning("Could not bind dedup key to incident (Redis): %s", exc)


async def _duplicate_outcome(
    session: AsyncSession,
    dedup: Deduplicator,
    existing: Incident,
    fingerprint: str,
) -> IngestOutcome | None:
    count = await _increment_occurrence(session, existing.incident_id)
    if count is None:
        return None
    await _bind_safe(dedup, fingerprint, existing.incident_id)
    return IngestOutcome(
        status="duplicate",
        incident_id=existing.incident_id,
        fingerprint=fingerprint,
        occurrence_count=count,
    )


def _build_incident(
    draft: IncidentDraft,
    fingerprint: str,
    scrubbed_payload: dict[str, Any],
    settings: Settings,
    project_config: ResolvedProjectConfig | None = None,
    workspace_id: UUID | None = None,
    sentry_snapshot: dict[str, Any] | None = None,
    base_commit: str | None = None,
) -> Incident:
    repo_url = (
        project_config.repo_url
        if project_config is not None and project_config.repo_url
        else settings.default_repo_url
    )
    service_name = draft.service_name
    if service_name in ("", "unknown") and project_config is not None:
        service_name = project_config.service_name or service_name
    if workspace_id is None and project_config is not None:
        workspace_id = project_config.workspace_id
    if sentry_snapshot:
        scrubbed_payload = {**scrubbed_payload, "sentry_snapshot": sentry_snapshot}
    return Incident(
        incident_id=uuid4().hex,
        workspace_id=workspace_id,
        fingerprint=fingerprint,
        source=draft.source,
        service_name=(service_name or "unknown")[:128],
        environment=(draft.environment or "unknown")[:32],
        exception_type=(draft.exception_type or "Error")[:256],
        error_summary=draft.error_summary[:2000],
        stack_trace=draft.stack_trace[:65536],
        top_frames=[frame.model_dump() for frame in draft.frames],
        trace_id=draft.trace_id[:64] if draft.trace_id else None,
        repo_url=repo_url,
        base_commit=base_commit or settings.default_base_commit or "HEAD",
        scrubbed_payload=scrubbed_payload,
        occurrence_count=1,
        status="triaging",
    )


async def process_ingest(
    *,
    session: AsyncSession,
    redis: Any,
    settings: Settings,
    payload: dict[str, Any],
    project_config: ResolvedProjectConfig | None = None,
    sentry_snapshot: dict[str, Any] | None = None,
    base_commit: str | None = None,
) -> IngestOutcome:
    """Process one webhook payload. Raises PayloadParseError for bad input.

    ``base_commit`` pins the revision the remediation clones. The demo flows
    pass the commit that still carries the seeded bug, so a run against a repo
    whose default branch has since been fixed still reproduces it.
    """
    scrubbed = scrub_json(payload)
    if not isinstance(scrubbed, dict):
        raise PayloadParseError("Webhook payload must be a JSON object")

    draft = parse_payload(scrubbed)
    fingerprint = compute_fingerprint(
        draft.exception_type,
        draft.frames,
        fallback=draft.culprit,
    )
    workspace_id = project_config.workspace_id if project_config is not None else None
    if workspace_id is None:
        _, workspace = await ensure_system_tenant(session)
        workspace_id = workspace.id
    dedup = Deduplicator(
        redis,
        settings.dedup_ttl_seconds,
        workspace_id=str(workspace_id) if workspace_id is not None else None,
    )

    try:
        acquired = await dedup.acquire(fingerprint)
    except Exception as exc:  # noqa: BLE001 - degrade to DB uniqueness on Redis outage
        logger.warning("Redis dedup gate unavailable, using DB fallback: %s", exc)
        acquired = True

    if not acquired:
        cached_id: str | None = None
        try:
            cached_id = await dedup.get_incident_id(fingerprint)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not read dedup key from Redis: %s", exc)

        if cached_id is not None:
            count = await _increment_occurrence(session, cached_id)
            if count is not None:
                return IngestOutcome(
                    status="duplicate",
                    incident_id=cached_id,
                    fingerprint=fingerprint,
                    occurrence_count=count,
                )

        # Another request may still hold the "pending" lock while inserting.
        for _ in range(5):
            await asyncio.sleep(0.05)
            existing = await _find_by_fingerprint(session, fingerprint, workspace_id)
            if existing is not None:
                outcome = await _duplicate_outcome(session, dedup, existing, fingerprint)
                if outcome is not None:
                    return outcome

    existing = await _find_by_fingerprint(session, fingerprint, workspace_id)
    if existing is not None:
        outcome = await _duplicate_outcome(session, dedup, existing, fingerprint)
        if outcome is not None:
            return outcome

    incident = _build_incident(
        draft,
        fingerprint,
        scrubbed,
        settings,
        project_config,
        workspace_id,
        sentry_snapshot,
        base_commit,
    )
    session.add(incident)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await _find_by_fingerprint(session, fingerprint, workspace_id)
        if existing is None:
            raise
        outcome = await _duplicate_outcome(session, dedup, existing, fingerprint)
        if outcome is None:
            raise
        return outcome

    await _bind_safe(dedup, fingerprint, incident.incident_id)
    return IngestOutcome(
        status="accepted",
        incident_id=incident.incident_id,
        fingerprint=fingerprint,
        occurrence_count=1,
    )
