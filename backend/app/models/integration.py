"""Per-project integration configuration with encrypted credentials."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.incident import utcnow


class ProjectIntegration(Base):
    """Active project credentials; secrets are stored Fernet-encrypted.

    ``repo_url`` is the canonical ``owner/repo`` slug. Missing credentials fall
    back to environment settings through ``resolve_project_config``.
    """

    __tablename__ = "project_integrations"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(128))
    repo_url: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    default_branch: Mapped[str] = mapped_column(String(128), default="main")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)

    encrypted_github_token: Mapped[str | None] = mapped_column(Text, nullable=True)

    observability_provider: Mapped[str] = mapped_column(String(16), default="sentry")
    observability_api_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    encrypted_observability_token: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    encrypted_webhook_secret: Mapped[str | None] = mapped_column(Text, nullable=True)

    llm_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    encrypted_llm_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
