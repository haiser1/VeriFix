"""Deterministic test-result parsing shared by patching and verification."""

from __future__ import annotations

import hashlib
import re

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_NOISE = (
    re.compile(r"0x[0-9a-fA-F]+"),
    re.compile(r"\b\d+\.\d+s\b"),
    re.compile(r"/tmp/[^\s:'\"]+"),
    re.compile(r"\b\d+ passed\b"),
    re.compile(r"\b\d+ failed\b"),
)
_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR)\s+([^\s:]+(?:::[^\s]+)?)", re.MULTILINE)
_GO_FAILED = re.compile(r"^--- FAIL:\s+([^\s]+)", re.MULTILINE)
_RUST_FAILED = re.compile(r"^test\s+(.+?)\s+\.\.\.\s+FAILED\s*$", re.MULTILINE)
_JEST_FAILED = re.compile(r"^\s*(?:✕|×)\s+(.+?)(?:\s+\(\d+ ms\))?\s*$", re.MULTILINE)
_MOCHA_FAILED = re.compile(r"^\s*\d+\)\s+(.+?)\s*$", re.MULTILINE)
_NODE_FAILED = re.compile(r"^not ok\s+\d+\s+(.+?)\s*$", re.MULTILINE)
_GENERIC_FAILED = re.compile(r"^FAIL(?:ED)?\s+([^\s]+)", re.MULTILINE)


def extract_failed_tests(output: str) -> list[str]:
    """Return stable failing-test identifiers from common test runners."""
    clean = _ANSI.sub("", output)
    found: list[str] = []
    for pattern in (
        _PYTEST_FAILED,
        _GO_FAILED,
        _RUST_FAILED,
        _JEST_FAILED,
        _MOCHA_FAILED,
        _NODE_FAILED,
        _GENERIC_FAILED,
    ):
        for match in pattern.finditer(clean):
            value = match.group(1).strip()
            if value and value not in found:
                found.append(value[:240])
    return found


def normalized_output_hash(output: str) -> str:
    normalized = _ANSI.sub("", output)
    for pattern in _NOISE:
        normalized = pattern.sub("", normalized)
    normalized = " ".join(normalized.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
