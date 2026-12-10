"""Sentry initialization for the demo target service.

Sentry is optional: without ``SENTRY_DSN`` the service starts normally and
unhandled exceptions stay local. The app reports unhandled request exceptions
as Sentry issues, and the logging integration sends standard ``logging`` records
at INFO and above to Sentry Logs. Issue events, unlike logs, can trigger
Sentry issue webhook alerts.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

logger = logging.getLogger(__name__)

DEFAULT_RELEASE = "orders-api@1.4.2"
DEFAULT_TRACES_SAMPLE_RATE = 0.1


def _sample_rate(raw: str | None) -> float:
    try:
        value = float(raw or DEFAULT_TRACES_SAMPLE_RATE)
    except ValueError:
        return 0.0
    return min(max(value, 0.0), 1.0)


def init_sentry(env: Mapping[str, str] | None = None) -> bool:
    """Initialize Sentry when a DSN is configured, otherwise do nothing."""
    values = os.environ if env is None else env
    dsn = values.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False

    environment = (
        values.get("SENTRY_ENVIRONMENT", "").strip()
        or values.get("DEMO_ENV", "").strip()
        or values.get("VERCEL_ENV", "").strip()
        or "production"
    )
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment,
            release=values.get("SENTRY_RELEASE", "").strip() or DEFAULT_RELEASE,
            traces_sample_rate=_sample_rate(values.get("SENTRY_TRACES_SAMPLE_RATE")),
            integrations=[LoggingIntegration(level=logging.INFO)],
            data_collection={"user_info": False, "http_bodies": []},
            max_request_body_size="never",
            _experiments={"agent_setup_complete": True},
        )
    except Exception:
        logger.warning("Sentry initialization failed", exc_info=True)
        return False
    logger.info("Sentry enabled for environment=%s", environment)
    return True
