"""Outbound notification dispatch, gated by ENABLE_NOTIFICATION_INTEGRATIONS."""

from __future__ import annotations

import logging

import httpx

from app.config import Settings
from app.core.config_resolver import ResolvedProjectConfig

logger = logging.getLogger(__name__)


async def dispatch_notification(
    settings: Settings,
    *,
    config: ResolvedProjectConfig | None = None,
    message: str,
    event: str = "remediation",
) -> bool:
    """Send one outbound notification; a clean no-op when the flag is off."""
    if not settings.enable_notification_integrations:
        return False
    webhook_url = config.notification.webhook_url if config is not None else None
    if not webhook_url:
        return False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            response = await client.post(webhook_url, json={"text": message, "event": event})
    except httpx.HTTPError as exc:
        logger.warning(
            "notification.dispatch_failed",
            extra={"event": "notification.dispatch_failed", "error": str(exc)},
        )
        return False
    return 200 <= response.status_code < 300
