"""Structured JSON logging and request correlation for the backend."""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl

from fastapi import Request
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings
from app.core.repo import normalize_repo_slug
from app.ingestion.scrubber import scrub_text

REQUEST_ID_HEADER = "X-Request-ID"
SERVICE_NAME = "verifix-backend"

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)
incident_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "incident_id", default=None
)
run_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "run_id", default=None
)
component_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "component", default=None
)

_CONTEXT_VARS = {
    "request_id": request_id_var,
    "incident_id": incident_id_var,
    "run_id": run_id_var,
    "component": component_var,
}

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_URL_USERINFO_RE = re.compile(r"(?P<scheme>https?://)[^/@\s]+@", re.IGNORECASE)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "color_message",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)

_request_logger = logging.getLogger("app.request")


def current_log_context() -> dict[str, str]:
    """The request/incident/run identifiers bound to the current context."""
    return {
        name: value
        for name, var in _CONTEXT_VARS.items()
        if (value := var.get()) is not None
    }


@contextlib.contextmanager
def bind_log_context(**fields: str | None) -> Iterator[None]:
    """Attach request/incident/run identifiers to every log in this context."""
    tokens: list[tuple[contextvars.ContextVar[str | None], contextvars.Token[str | None]]] = []
    for name, value in fields.items():
        var = _CONTEXT_VARS.get(name)
        if var is not None and value is not None:
            tokens.append((var, var.set(value)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


class JsonFormatter(logging.Formatter):
    """Render one log record as a single JSON object."""

    def __init__(self, *, environment: str, service: str = SERVICE_NAME) -> None:
        super().__init__()
        self._environment = environment
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": scrub_text(record.getMessage()),
            "service": self._service,
            "environment": self._environment,
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
                payload.setdefault(key, value)
        for name, var in _CONTEXT_VARS.items():
            value = var.get()
            if value is not None:
                payload[name] = value
        if record.exc_info:
            exc_type, exc_value, _ = record.exc_info
            payload["exception"] = {
                "type": getattr(exc_type, "__name__", str(exc_type)),
                "message": scrub_text(str(exc_value)),
                "stacktrace": scrub_text(self.formatException(record.exc_info)),
            }
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


class _StreamHandler(logging.StreamHandler):  # type: ignore[type-arg]
    verifix_handler = True


def configure_logging(settings: Settings) -> None:
    """Install one JSON handler on the root logger and keep uvicorn in line."""
    level = logging.getLevelNamesMapping().get(str(settings.log_level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    for existing in list(root.handlers):
        if getattr(existing, "verifix_handler", False):
            root.removeHandler(existing)

    handler = _StreamHandler(sys.stdout)
    if settings.log_json:
        handler.setFormatter(JsonFormatter(environment=settings.app_env))
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    root.addHandler(handler)
    logging.captureWarnings(True)

    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
        uvicorn_logger.setLevel(level)

    access_logger = logging.getLogger("uvicorn.access")
    access_logger.handlers.clear()
    access_logger.propagate = False
    access_logger.disabled = True


def safe_repo_slug(value: str | None) -> str | None:
    """Log only an owner/repo slug, never a URL that may carry credentials."""
    if not value:
        return None
    try:
        return normalize_repo_slug(value)
    except ValueError:
        return None


def safe_error(error: BaseException | str) -> str:
    """Scrub credentials and PII from exception text before logging it."""
    text = _URL_USERINFO_RE.sub(r"\g<scheme>[REDACTED]@", str(error))
    return scrub_text(text)[:2000]


def request_log_fields(request: Request) -> dict[str, Any]:
    """Safe request metadata. Never include query values or raw headers."""
    return {
        "method": request.method,
        "path": request.url.path,
        "query_keys": sorted({key for key, _ in request.query_params.multi_items()})[:20],
        "client_ip": request.client.host if request.client else None,
        "content_type": request.headers.get("content-type"),
        "repo": safe_repo_slug(request.headers.get("x-verifix-repo")),
        "service": (request.headers.get("x-verifix-service") or "")[:128] or None,
    }


def log_validation_failure(
    request: Request,
    errors: list[dict[str, Any]],
    body: Any,
) -> None:
    """Log why FastAPI rejected a body without persisting the body itself."""
    compact_errors = []
    for error in errors:
        location = error.get("loc", ())
        compact_errors.append(
            {
                "loc": [str(part) for part in location]
                if isinstance(location, (list, tuple))
                else [str(location)],
                "type": error.get("type"),
                "msg": error.get("msg"),
            }
        )

    body_keys: list[str] | None = None
    body_kind: str | None = None
    body_size: int | None = None
    if isinstance(body, dict):
        body_kind = "object"
        body_keys = sorted(str(key)[:100] for key in body)[:20]
    elif isinstance(body, list):
        body_kind = "array"
        body_size = len(body)
    elif isinstance(body, (bytes, str)):
        body_kind = "text"
        body_size = len(body)

    _request_logger.warning(
        "request.validation_failed",
        extra={
            "event": "http.validation_failed",
            **request_log_fields(request),
            "validation_error_count": len(compact_errors),
            "validation_errors": compact_errors[:20],
            "body_kind": body_kind,
            "body_keys": body_keys,
            "body_size": body_size,
        },
    )


class RequestContextMiddleware:
    """Assign a request ID, expose it, and log one completion record per request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming_id = Headers(scope=scope).get(REQUEST_ID_HEADER)
        request_id = (
            incoming_id
            if incoming_id and _REQUEST_ID_RE.fullmatch(incoming_id)
            else uuid.uuid4().hex
        )
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        response_started = False
        logged = False

        def log_completion() -> None:
            nonlocal logged
            if logged:
                return
            logged = True
            level = (
                logging.ERROR
                if status_code >= 500
                else logging.WARNING
                if status_code >= 400
                else logging.INFO
            )
            _request_logger.log(
                level,
                "request.completed",
                extra={
                    "event": "http.request",
                    **_scope_fields(scope),
                    "status_code": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                response_started = True
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
            await send(message)
            # Log before Starlette runs background tasks, so request latency stays real.
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                log_completion()

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            _request_logger.exception(
                "request.failed",
                extra={"event": "http.request_failed", **_scope_fields(scope)},
            )
            raise
        finally:
            if not response_started:
                status_code = 500
            log_completion()
            request_id_var.reset(token)


def _scope_fields(scope: Scope) -> dict[str, Any]:
    query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
    client = scope.get("client")
    return {
        "method": scope.get("method"),
        "path": scope.get("path"),
        "query_keys": sorted({key for key, _ in query})[:20],
        "client_ip": client[0] if client else None,
        "content_type": Headers(scope=scope).get("content-type"),
    }
