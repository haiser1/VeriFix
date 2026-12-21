"""Normalized integration configuration: Hub-and-Spoke project wiring."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from app.db import Base
from app.models.tenant import TenantScopedMixin, utcnow

if TYPE_CHECKING:
    from app.models.sandbox import SandboxProfile


class VcsIntegration(TenantScopedMixin, Base):
    """Version-control provider credentials and endpoint."""

    __tablename__ = "vcs_integrations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32), default="github")
    api_url: Mapped[str] = mapped_column(String(512), default="https://api.github.com")
    auth_mode: Mapped[str] = mapped_column(String(24), default="github_app")
    installation_id: Mapped[int | None] = mapped_column(
        BigInteger, unique=True, index=True, nullable=True
    )
    account_login: Mapped[str | None] = mapped_column(String(128), nullable=True)
    account_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    encrypted_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_hint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    projects: Mapped[list[Project]] = relationship(back_populates="vcs_integration")


class ObservabilityIntegration(TenantScopedMixin, Base):
    """Sentry/OTLP endpoint, credentials, and webhook signing secret."""

    __tablename__ = "observability_integrations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32), default="sentry")
    api_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    logs_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    org_slug: Mapped[str | None] = mapped_column(String(128), nullable=True)
    auth_mode: Mapped[str] = mapped_column(String(24), default="sentry_app")
    installation_uuid: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    encrypted_api_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_hint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    encrypted_webhook_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    projects: Mapped[list[Project]] = relationship(back_populates="observability_integration")


class LlmIntegration(TenantScopedMixin, Base):
    """Provider/model/API-key configuration for agent inference."""

    __tablename__ = "llm_integrations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32))
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fast_model: Mapped[str] = mapped_column(String(128), default="")
    reasoning_model: Mapped[str] = mapped_column(String(128), default="")
    encrypted_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    api_key_hint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    projects: Mapped[list[Project]] = relationship(back_populates="llm_integration")


class NotificationIntegration(TenantScopedMixin, Base):
    """Outbound notification target such as a Slack webhook."""

    __tablename__ = "notification_integrations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    provider: Mapped[str] = mapped_column(String(32), default="slack")
    encrypted_webhook_url: Mapped[str] = mapped_column(Text, default="")
    webhook_hint: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )

    projects: Mapped[list[Project]] = relationship(back_populates="notification_integration")


class Project(TenantScopedMixin, Base):
    """Hub project linking one record from each integration spoke."""

    __tablename__ = "projects"
    __table_args__ = (
        # Unique per workspace: two tenants may both track "orders-api".
        Index("uq_projects_workspace_service_name", "workspace_id", "service_name", unique=True),
        Index("uq_projects_workspace_repo_url", "workspace_id", "repo_url", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128))
    repo_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(128), default="main")
    service_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    observability_project_slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sentry_project_slug = synonym("observability_project_slug")
    vcs_integration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("vcs_integrations.id", ondelete="SET NULL"),
        nullable=True,
    )
    observability_integration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("observability_integrations.id", ondelete="SET NULL"),
        nullable=True,
    )
    llm_integration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("llm_integrations.id", ondelete="SET NULL"),
        nullable=True,
    )
    notification_integration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("notification_integrations.id", ondelete="SET NULL"),
        nullable=True,
    )
    sandbox_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("sandbox_profiles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    branch_prefix: Mapped[str] = mapped_column(String(128), default="fix/verifix-")
    confidence_threshold: Mapped[float] = mapped_column(Float, default=0.85)
    test_command_override: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    auto_remediate: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # Demo projects carry the seeded scenarios and their trigger UI; real
    # repo-connected projects keep production incident history clean.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    vcs_integration: Mapped[VcsIntegration | None] = relationship(back_populates="projects")
    observability_integration: Mapped[ObservabilityIntegration | None] = relationship(
        back_populates="projects"
    )
    llm_integration: Mapped[LlmIntegration | None] = relationship(back_populates="projects")
    notification_integration: Mapped[NotificationIntegration | None] = relationship(
        back_populates="projects"
    )
    sandbox_profile: Mapped[SandboxProfile | None] = relationship(
        "SandboxProfile", back_populates="projects", lazy="selectin"
    )
