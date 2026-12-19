from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.tenant import TenantScopedMixin
from app.models.tenant import utcnow as utcnow


class Incident(TenantScopedMixin, Base):
    """Clean, deduplicated incident record persisted before any LLM access."""

    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "fingerprint", name="uq_incidents_workspace_fingerprint"),
    )

    incident_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(16))
    service_name: Mapped[str] = mapped_column(String(128), default="unknown")
    environment: Mapped[str] = mapped_column(String(32), default="unknown")

    exception_type: Mapped[str] = mapped_column(String(256))
    error_summary: Mapped[str] = mapped_column(Text)
    stack_trace: Mapped[str] = mapped_column(Text, default="")
    top_frames: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    repo_url: Mapped[str] = mapped_column(String(512), default="")
    base_commit: Mapped[str] = mapped_column(String(64), default="HEAD")

    scrubbed_payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="triaging")
    failure_reason: Mapped[str] = mapped_column(Text, default="")
    last_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def sentry_snapshot(self) -> dict[str, Any]:
        payload = self.scrubbed_payload
        if not isinstance(payload, dict):
            return {}
        snapshot = payload.get("sentry_snapshot")
        return snapshot if isinstance(snapshot, dict) else {}
