"""Configurable sandbox profiles linked to Hub Projects."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.incident import utcnow

if TYPE_CHECKING:
    from app.models.integrations import Project


class SandboxProfile(Base):
    """Reusable, reproducible sandbox image specification for one ecosystem."""

    __tablename__ = "sandbox_profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    ecosystem: Mapped[str] = mapped_column(String(32), index=True)
    base_image: Mapped[str] = mapped_column(String(128))
    system_packages: Mapped[list[str]] = mapped_column(JSON, default=list)
    language_packages: Mapped[list[str]] = mapped_column(JSON, default=list)
    default_test_command: Mapped[str] = mapped_column(String(255))

    memory_limit_mb: Mapped[int] = mapped_column(Integer, default=512)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)

    config_hash: Mapped[str] = mapped_column(String(64), index=True)
    cached_image_tag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    build_status: Mapped[str] = mapped_column(String(32), default="pending")
    build_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    projects: Mapped[list[Project]] = relationship("Project", back_populates="sandbox_profile")
