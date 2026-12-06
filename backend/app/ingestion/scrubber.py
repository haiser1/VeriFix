"""Deterministic, pre-LLM secret and PII scrubbing.

Every inbound webhook payload and every pulled log line MUST pass through this
module before it is persisted or sent to a model. The scrubber is text-based and
idempotent so it can safely run more than once on the same record.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"^(?:[a-z0-9]+[_-])*(?:"
    r"password|passwd|pwd|secret|client[_-]?secret|"
    r"api[_-]?key|apikey|x[_-]api[_-]key|"
    r"authorization|proxy[_-]?authorization|cookie|set[_-]?cookie|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"private[_-]?key|session[_-]?id|token"
    r")$",
    re.IGNORECASE,
)

_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
        "[REDACTED_JWT]",
    ),
    (
        re.compile(r"(?i)\b(aws_access_key_id|aws_secret_access_key)\b(\s*[:=]\s*)\S+"),
        r"\1\2[REDACTED_AWS_CREDENTIAL]",
    ),
    (
        re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
        "[REDACTED_AWS_KEY]",
    ),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (
        re.compile(r"(?i)\b(bearer)(\s+)[A-Za-z0-9\-._~+/]+=*"),
        r"\1\2[REDACTED_TOKEN]",
    ),
    (
        re.compile(r"(?i)\b(basic)(\s+)[A-Za-z0-9+/=]{8,}"),
        r"\1\2[REDACTED_TOKEN]",
    ),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|apikey|x[_-]api[_-]key)"
            r"(\s*[:=]\s*)(['\"]?)([A-Za-z0-9_\-]{6,})"
        ),
        r"\1\2\3[REDACTED_API_KEY]",
    ),
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|client[_-]?secret|secret|"
            r"access[_-]?token|refresh[_-]?token|id[_-]?token|token)"
            r"(\s*[:=]\s*)(['\"]?)([^\s'\",}&]+)"
        ),
        r"\1\2\3[REDACTED_SECRET]",
    ),
    (
        re.compile(
            r"(?i)([?&](?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|"
            r"token|password|secret)=)[^&\s#]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        "[REDACTED_EMAIL]",
    ),
)


def scrub_text(text: str) -> str:
    """Mask known secret/PII shapes inside a free-form string."""
    scrubbed = text
    for pattern, replacement in _TEXT_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def scrub_value(value: Any) -> Any:
    """Recursively scrub a JSON-like value, masking sensitive keys wholesale."""
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        cleaned: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.match(key):
                cleaned[key] = REDACTED
            else:
                cleaned[key] = scrub_value(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [scrub_value(item) for item in value]
    return value


def scrub_json(payload: Any) -> Any:
    """Entry point used by ingestion for arbitrary webhook JSON."""
    return scrub_value(payload)
