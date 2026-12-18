"""Normalize Sentry-compatible and OpenTelemetry (OTLP/JSON) error payloads.

The input is expected to have already passed through ``scrubber.scrub_json``.
Parsers are intentionally defensive: observability webhooks vary across
versions and vendors, so extraction is best-effort but deterministic.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal

from app.schemas import Frame, IncidentDraft

Source = Literal["sentry", "otel"]

_STACK_FRAME_RE = re.compile(
    r'File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<function>[^\n]+))?'
)


class PayloadParseError(ValueError):
    """Raised when a webhook payload cannot be normalized into an incident."""


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _as_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return None


def _looks_in_app(filename: str) -> bool:
    if not filename:
        return False
    normalized = filename.replace("\\", "/")
    markers = (
        "site-packages/",
        "dist-packages/",
        "node_modules/",
        "<frozen",
        "/usr/lib/python",
    )
    return not any(marker in normalized for marker in markers)


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _format_stack(frames: list[Frame], exception_type: str, error_summary: str) -> str:
    lines = ["Traceback (most recent call last):"]
    for frame in frames:
        lines.append(f'  File "{frame.filename}", line {frame.lineno or 0}, in {frame.function}')
        if frame.context_line:
            lines.append(f"    {frame.context_line.strip()}")
    lines.append(f"{exception_type}: {error_summary}".strip())
    return "\n".join(lines)


def _parse_stack_text(text: str) -> list[Frame]:
    frames: list[Frame] = []
    for match in _STACK_FRAME_RE.finditer(text):
        filename = match.group("file").strip()
        frames.append(
            Frame(
                filename=filename,
                function=(match.group("function") or "<module>").strip(),
                lineno=int(match.group("line")),
                in_app=_looks_in_app(filename),
            )
        )
    return frames


def detect_source(payload: dict[str, Any]) -> Source:
    if "resourceSpans" in payload or "resource_spans" in payload:
        return "otel"
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("event"), dict):
        return "sentry"
    if isinstance(payload.get("event"), dict):
        return "sentry"
    if "exception" in payload:
        return "sentry"
    raise PayloadParseError(
        "Unsupported webhook payload: expected Sentry event JSON or OTLP/JSON resourceSpans"
    )


def _sentry_tags(event: dict[str, Any]) -> dict[str, str]:
    raw = event.get("tags")
    tags: dict[str, str] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str):
                tags[key.lower()] = str(value)
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                key = entry.get("key")
                if isinstance(key, str):
                    tags[key.lower()] = str(entry.get("value", ""))
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                tags[str(entry[0]).lower()] = str(entry[1])
    return tags


def _sentry_context_line(raw: dict[str, Any], lineno: int | None) -> str | None:
    context_line = _as_str(raw.get("context_line")) or _as_str(raw.get("contextLine"))
    if context_line:
        return context_line
    context = _as_list(raw.get("context"))
    lines = [
        entry for entry in context
        if isinstance(entry, (list, tuple)) and len(entry) >= 2
    ]
    for entry in lines:
        if lineno is not None and _as_int(entry[0]) == lineno:
            return _as_str(entry[1]) or None
    return _as_str(lines[-1][1]) or None if lines else None


def _sentry_frame(raw: dict[str, Any]) -> Frame:
    filename = (
        _as_str(raw.get("filename"))
        or _as_str(raw.get("abs_path"))
        or _as_str(raw.get("absPath"))
        or _as_str(raw.get("module"))
        or "<unknown>"
    )
    in_app_raw = raw.get("in_app") if raw.get("in_app") is not None else raw.get("inApp")
    in_app = bool(in_app_raw) if in_app_raw is not None else _looks_in_app(filename)
    lineno_raw = raw.get("lineno") if raw.get("lineno") is not None else raw.get("lineNo")
    lineno = _as_int(lineno_raw)
    return Frame(
        filename=filename,
        function=_as_str(raw.get("function")) or "<module>",
        lineno=lineno,
        in_app=in_app,
        context_line=_sentry_context_line(raw, lineno),
    )


def _sentry_entries(event: dict[str, Any]) -> tuple[list[Any], str]:
    """Read exception values and message from a Sentry issue-event API response."""
    exception_values: list[Any] = []
    message = ""
    for entry_raw in _as_list(event.get("entries")):
        entry = _as_dict(entry_raw)
        data = _as_dict(entry.get("data"))
        if entry.get("type") == "exception" and not exception_values:
            exception_values = _as_list(data.get("values"))
        elif entry.get("type") == "message" and not message:
            message = _as_str(data.get("formatted")) or _as_str(data.get("message"))
    return exception_values, message


def _parse_sentry(payload: dict[str, Any]) -> IncidentDraft:
    data = _as_dict(payload.get("data"))
    event = _as_dict(data.get("event")) if data.get("event") else _as_dict(payload.get("event"))
    if not event:
        event = payload

    exception_values = _as_list(_as_dict(event.get("exception")).get("values"))
    entry_message = ""
    if not exception_values:
        exception_values, entry_message = _sentry_entries(event)
    exception: dict[str, Any] = {}
    for candidate in reversed(exception_values):
        if isinstance(candidate, dict) and (
            candidate.get("type") or candidate.get("value") or candidate.get("stacktrace")
        ):
            exception = candidate
            break

    metadata = _as_dict(event.get("metadata"))
    message = (
        _as_str(event.get("message"))
        or _as_str(_as_dict(event.get("logentry")).get("formatted"))
        or entry_message
    )
    if exception:
        exception_type = _as_str(exception.get("type")) or "Error"
        error_summary = _as_str(exception.get("value"))
    elif message or _as_str(metadata.get("value")):
        exception_type = _as_str(metadata.get("type")) or "Error"
        error_summary = message or _as_str(metadata.get("value"))
    elif isinstance(event.get("exception"), dict):
        exception_type = "Error"
        error_summary = ""
    else:
        raise PayloadParseError("Sentry payload is missing exception details")

    raw_frames = _as_list(_as_dict(exception.get("stacktrace")).get("frames"))
    if not raw_frames:
        raw_frames = _as_list(_as_dict(event.get("stacktrace")).get("frames"))
    frames = [_sentry_frame(item) for item in raw_frames if isinstance(item, dict)]

    tags = _sentry_tags(event)
    contexts = _as_dict(event.get("contexts"))
    trace_context = _as_dict(contexts.get("trace"))
    trace_id = _as_str(trace_context.get("trace_id")) or _as_str(tags.get("trace_id")) or None

    service_name = (
        tags.get("service") or tags.get("service_name") or tags.get("app_name") or "unknown"
    )
    environment = _as_str(event.get("environment")) or tags.get("environment") or "unknown"

    culprit = _as_str(event.get("culprit"))
    if not culprit and frames:
        innermost = frames[-1]
        culprit = f"{innermost.filename}:{innermost.function}"

    return IncidentDraft(
        source="sentry",
        exception_type=exception_type,
        error_summary=error_summary,
        stack_trace=_format_stack(frames, exception_type, error_summary),
        frames=frames,
        trace_id=trace_id,
        service_name=service_name,
        environment=environment,
        culprit=culprit or "unknown",
        occurred_at=_parse_timestamp(
            event.get("timestamp") or event.get("dateCreated") or event.get("date_created")
        ),
    )


def _otel_attribute_value(value: Any) -> Any:
    raw = _as_dict(value)
    for key in ("stringValue", "string_value", "bytesValue", "bytes_value"):
        if key in raw:
            return raw[key]
    for key in ("intValue", "int_value"):
        if key in raw:
            return _as_int(raw[key])
    for key in ("doubleValue", "double_value"):
        if key in raw and isinstance(raw[key], (int, float)):
            return float(raw[key])
    for key in ("boolValue", "bool_value"):
        if key in raw:
            return bool(raw[key])
    array_value = _as_dict(raw.get("arrayValue") or raw.get("array_value"))
    if array_value:
        return [_otel_attribute_value(item) for item in _as_list(array_value.get("values"))]
    kvlist_value = _as_dict(raw.get("kvlistValue") or raw.get("kvlist_value"))
    if kvlist_value:
        return _otel_attributes(kvlist_value.get("values"))
    return None


def _otel_attributes(items: Any) -> dict[str, Any]:
    attributes: dict[str, Any] = {}
    for item in _as_list(items):
        entry = _as_dict(item)
        key = _as_str(entry.get("key"))
        if key:
            attributes[key] = _otel_attribute_value(entry.get("value"))
    return attributes


def _otel_status_is_error(status: dict[str, Any]) -> bool:
    code = status.get("code")
    return code in (2, "2", "STATUS_CODE_ERROR", "Error", "ERROR")


def _parse_otel(payload: dict[str, Any]) -> IncidentDraft:
    resource_spans = _as_list(payload.get("resourceSpans") or payload.get("resource_spans"))
    if not resource_spans:
        raise PayloadParseError("OTLP payload is missing resourceSpans")

    for resource_span_raw in resource_spans:
        resource_span = _as_dict(resource_span_raw)
        resource = _as_dict(resource_span.get("resource"))
        resource_attrs = _otel_attributes(resource.get("attributes"))
        service_name = (
            _as_str(resource_attrs.get("service.name"))
            or _as_str(resource_attrs.get("service_name"))
            or "unknown"
        )
        environment = (
            _as_str(resource_attrs.get("deployment.environment"))
            or _as_str(resource_attrs.get("deployment.environment.name"))
            or _as_str(resource_attrs.get("environment"))
            or "unknown"
        )

        scope_spans = _as_list(resource_span.get("scopeSpans") or resource_span.get("scope_spans"))
        for scope_span_raw in scope_spans:
            scope_span = _as_dict(scope_span_raw)
            for span_raw in _as_list(scope_span.get("spans")):
                span = _as_dict(span_raw)
                span_attrs = _otel_attributes(span.get("attributes"))
                status = _as_dict(span.get("status"))

                exception_attrs: dict[str, Any] = {}
                for event_raw in _as_list(span.get("events")):
                    event = _as_dict(event_raw)
                    candidate = _otel_attributes(event.get("attributes"))
                    if _as_str(event.get("name")) == "exception" or candidate.get("exception.type"):
                        exception_attrs = candidate
                        break

                exception_type = _as_str(
                    exception_attrs.get("exception.type") or span_attrs.get("exception.type")
                )
                error_summary = _as_str(
                    exception_attrs.get("exception.message")
                    or span_attrs.get("exception.message")
                    or status.get("message")
                )
                if not exception_type:
                    if not _otel_status_is_error(status) or not error_summary:
                        continue
                    exception_type = "Error"

                stack_text = _as_str(
                    exception_attrs.get("exception.stacktrace")
                    or span_attrs.get("exception.stacktrace")
                )
                frames = _parse_stack_text(stack_text)
                trace_id = _as_str(span.get("traceId") or span.get("trace_id")) or None
                culprit = _as_str(span.get("name")) or (
                    f"{frames[-1].filename}:{frames[-1].function}" if frames else "unknown"
                )

                occurred_at: datetime | None = None
                start_nanos = span.get("startTimeUnixNano") or span.get("start_time_unix_nano")
                if isinstance(start_nanos, str) and start_nanos.isdigit():
                    try:
                        occurred_at = datetime.fromtimestamp(
                            int(start_nanos) / 1_000_000_000, tz=UTC
                        )
                    except (OverflowError, OSError, ValueError):
                        occurred_at = None

                return IncidentDraft(
                    source="otel",
                    exception_type=exception_type,
                    error_summary=error_summary,
                    stack_trace=stack_text or _format_stack(frames, exception_type, error_summary),
                    frames=frames,
                    trace_id=trace_id,
                    service_name=service_name,
                    environment=environment,
                    culprit=culprit,
                    occurred_at=occurred_at,
                )

    raise PayloadParseError("OTLP payload contains no error span with exception details")


def parse_payload(payload: dict[str, Any]) -> IncidentDraft:
    source = detect_source(payload)
    try:
        if source == "otel":
            return _parse_otel(payload)
        return _parse_sentry(payload)
    except PayloadParseError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise PayloadParseError(f"Malformed {source} payload: {exc}") from exc
