"""Sentry reporting for the backend: errors, traces, and logs.

Sentry is optional: with no ``SENTRY_DSN`` the app runs normally and nothing
leaves the process. Every event and log passes through the ingestion scrubber so
credentials and PII never reach Sentry.
"""

from __future__ import annotations

import logging

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.types import Event, Hint, Log

from app.config import Settings
from app.core.logging_config import current_log_context
from app.ingestion.scrubber import scrub_value

logger = logging.getLogger(__name__)


def _scrub_event(event: Event, hint: Hint) -> Event:
    return scrub_value(event)  # type: ignore[no-any-return]


def _scrub_log(log: Log, hint: Hint) -> Log:
    attributes = log.setdefault("attributes", {})
    for name, value in current_log_context().items():
        attributes.setdefault(name, value)
    return scrub_value(log)  # type: ignore[no-any-return]


def configure_sentry(settings: Settings) -> bool:
    """Initialize Sentry when a DSN is configured, otherwise do nothing."""
    dsn = settings.sentry_dsn.strip()
    if not dsn:
        return False

    rate = min(max(settings.sentry_traces_sample_rate, 0.0), 1.0)
    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=settings.app_env,
            traces_sample_rate=rate,
            integrations=[LoggingIntegration(level=logging.INFO)],
            data_collection={"user_info": False, "http_bodies": []},
            max_request_body_size="never",
            before_send=_scrub_event,
            before_send_log=_scrub_log,
        )
    except Exception:
        logger.warning("Sentry initialization failed", exc_info=True)
        return False
    logger.info("Sentry enabled for environment=%s", settings.app_env)
    return True


def capture_exception(exc: BaseException) -> None:
    """Report an exception as a Sentry issue; a no-op when Sentry is not configured."""
    sentry_sdk.capture_exception(exc)
