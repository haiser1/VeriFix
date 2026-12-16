"""Fingerprinting and Redis-backed deduplication.

Fingerprint contract (from AGENTS.md):
    SHA-256(exception_type + top 3 in-app frames)

The Redis gate uses SET NX with a 900-second TTL. The database has a unique
constraint on the fingerprint as a durable backstop if Redis is unavailable.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from app.schemas import Frame

_KEY_PREFIX = "verifix:dedup:"
_PENDING = "pending"


def normalize_filename(filename: str) -> str:
    normalized = filename.replace("\\", "/").strip()
    if "site-packages/" in normalized:
        normalized = normalized.split("site-packages/", 1)[1]
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if "app" in parts:
        parts = parts[parts.index("app") :]
    elif len(parts) > 3:
        parts = parts[-3:]
    return "/".join(parts)


def compute_fingerprint(
    exception_type: str,
    frames: Sequence[Frame],
    fallback: str = "",
) -> str:
    """Stable SHA-256 fingerprint of the exception type + 3 innermost in-app frames."""
    in_app_frames = [frame for frame in frames if frame.in_app] or list(frames)
    top_frames = in_app_frames[-3:]
    normalized = [
        {
            "file": normalize_filename(frame.filename),
            "function": frame.function.strip(),
            "line": frame.lineno or 0,
        }
        for frame in top_frames
    ]
    if not normalized:
        normalized = [{"fallback": fallback or "unknown"}]
    material = json.dumps(
        {"exception_type": exception_type, "frames": normalized},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class Deduplicator:
    """Small typed wrapper around Redis SETNX semantics.

    The key is namespaced by workspace so one tenant's event never resolves to
    another tenant's incident.
    """

    def __init__(
        self,
        redis_client: Any,
        ttl_seconds: int,
        workspace_id: str | None = None,
    ) -> None:
        self._redis = redis_client
        self._ttl = ttl_seconds
        self._workspace_id = workspace_id or "default"

    def key(self, fingerprint: str) -> str:
        return f"{_KEY_PREFIX}{self._workspace_id}:{fingerprint}"

    async def acquire(self, fingerprint: str) -> bool:
        """Return True when this event won the dedup window lock."""
        result = await self._redis.set(
            self.key(fingerprint),
            _PENDING,
            nx=True,
            ex=self._ttl,
        )
        return bool(result)

    async def get_incident_id(self, fingerprint: str) -> str | None:
        value = await self._redis.get(self.key(fingerprint))
        if value is None:
            return None
        text = value.decode() if isinstance(value, bytes) else str(value)
        if text == _PENDING or not text:
            return None
        return text

    async def bind(self, fingerprint: str, incident_id: str) -> None:
        await self._redis.set(self.key(fingerprint), incident_id, ex=self._ttl)
