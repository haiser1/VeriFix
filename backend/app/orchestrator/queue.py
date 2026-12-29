"""Durable remediation queue backed by Redis Streams.

A remediation run takes minutes because the LLM and the sandbox are slow, so it
must not hold a database connection for its duration. The HTTP endpoints only
record the run and hand it to this queue; a worker in the app lifespan picks it
up and runs it outside the request.

Redis Streams with a consumer group gives the queue the properties this needs:
entries survive a restart, ``XACK`` marks a finished run, and ``XAUTOCLAIM``
hands an orphaned entry to a new worker.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from typing import Any

from app.core.logging_config import safe_error

logger = logging.getLogger(__name__)

_QUEUE_STREAM = "verifix:remediation:queue"
_QUEUE_GROUP = "verifix-workers"
# The stream is trimmed so a crash loop cannot grow it without bound.
_STREAM_MAX_LEN = 10_000
# A pending entry older than this is considered abandoned and re-claimed.
# Twenty minutes sits above the worst-case remediation duration so a live run
# is never taken over mid-flight.
_CLAIM_MIN_IDLE_MS = 1_200_000
# How often the worker looks for abandoned entries. Checking on every loop
# would double the command rate for no benefit: an entry only becomes
# claimable after _CLAIM_MIN_IDLE_MS of silence.
_CLAIM_INTERVAL_SECONDS = 300.0
_BLOCK_MS = 20_000


class QueueUnavailable(RuntimeError):
    """Raised when the queue cannot accept work."""


@dataclass(frozen=True)
class QueuedRun:
    """One unit of queued remediation work."""

    incident_id: str
    run_id: str
    resume: bool = False
    restart: bool = False

    def to_fields(self) -> dict[str, str]:
        return {
            "incident_id": self.incident_id,
            "run_id": self.run_id,
            "resume": "1" if self.resume else "0",
            "restart": "1" if self.restart else "0",
        }

    @classmethod
    def from_fields(cls, fields: dict[str, Any]) -> QueuedRun | None:
        incident_id = str(fields.get("incident_id") or "")
        run_id = str(fields.get("run_id") or "")
        if not incident_id or not run_id:
            return None
        return cls(
            incident_id=incident_id,
            run_id=run_id,
            resume=str(fields.get("resume") or "0") == "1",
            restart=str(fields.get("restart") or "0") == "1",
        )


class RemediationQueue:
    """Enqueue and consume remediation runs over a Redis Stream."""

    def __init__(
        self,
        redis: Any,
        *,
        group: str = _QUEUE_GROUP,
        consumer: str = "worker-1",
        max_len: int = _STREAM_MAX_LEN,
        block_ms: int = _BLOCK_MS,
        claim_interval_seconds: float = _CLAIM_INTERVAL_SECONDS,
        claim_min_idle_ms: int = _CLAIM_MIN_IDLE_MS,
    ) -> None:
        self._redis = redis
        self._group = group
        self._consumer = consumer
        self._max_len = max_len
        self._block_ms = block_ms
        self._claim_interval = claim_interval_seconds
        self._claim_min_idle_ms = claim_min_idle_ms
        self._next_claim_at = 0.0
        self._group_ready = False

    def _reset_if_nogroup(self, exc: Exception) -> None:
        if "NOGROUP" in str(exc):
            self._group_ready = False

    @property
    def stream(self) -> str:
        return _QUEUE_STREAM

    @property
    def consumer(self) -> str:
        return self._consumer

    async def ensure_group(self) -> None:
        """Create the consumer group if it does not exist yet.

        The result is remembered so the worker does not spend a Redis command
        on every poll.
        """
        if self._group_ready:
            return
        try:
            await self._redis.xgroup_create(
                _QUEUE_STREAM, self._group, id="0", mkstream=True
            )
        except Exception as exc:  # noqa: BLE001 - BUSYGROUP means it exists
            if "BUSYGROUP" not in str(exc):
                raise
        self._group_ready = True

    async def enqueue(self, work: QueuedRun) -> str:
        """Add one run to the queue and return its stream entry id."""
        try:
            await self.ensure_group()
            return str(
                await self._redis.xadd(
                    _QUEUE_STREAM, work.to_fields(), maxlen=self._max_len, approximate=True
                )
            )
        except Exception as exc:  # noqa: BLE001 - the caller turns this into a 503
            self._reset_if_nogroup(exc)
            raise QueueUnavailable(str(exc)) from exc

    async def claim(self) -> tuple[str, QueuedRun | None] | None:
        """Read one entry, first re-claiming work abandoned by a dead worker.

        Returns ``(entry_id, work)`` where ``work`` is ``None`` for an entry
        that cannot be parsed, so the caller can acknowledge and skip it.
        Redis errors raise ``QueueUnavailable`` so the worker can back off
        instead of mistaking them for an empty queue.
        """
        try:
            await self.ensure_group()
        except Exception as exc:  # noqa: BLE001 - Redis is not the source of truth
            self._reset_if_nogroup(exc)
            logger.warning(
                "queue.group_unavailable",
                extra={"event": "queue.group_unavailable", "error": safe_error(exc)},
            )
            raise QueueUnavailable(str(exc)) from exc
        # XAUTOCLAIM costs a command on every call, and a hosted Redis bills per
        # command, so only look for abandoned work occasionally. An entry cannot
        # be re-claimed until _CLAIM_MIN_IDLE_MS has passed anyway.
        now = time.monotonic()
        if now >= self._next_claim_at:
            self._next_claim_at = now + self._claim_interval
            try:
                claimed = await self._redis.xautoclaim(
                    _QUEUE_STREAM,
                    self._group,
                    self._consumer,
                    self._claim_min_idle_ms,
                    count=1,
                )
            except Exception as exc:  # noqa: BLE001 - Redis is not the source of truth
                self._reset_if_nogroup(exc)
                logger.warning(
                    "queue.claim_failed",
                    extra={"event": "queue.claim_failed", "error": safe_error(exc)},
                )
                raise QueueUnavailable(str(exc)) from exc
            if claimed:
                # XAUTOCLAIM replies with [next_id, entries, deleted_ids].
                entries = claimed[1] if len(claimed) > 1 else []
                pair = self._first_entry(entries)
                if pair is not None:
                    return pair
        try:
            streams = await self._redis.xreadgroup(
                self._group,
                self._consumer,
                {_QUEUE_STREAM: ">"},
                count=1,
                block=self._block_ms,
            )
        except Exception as exc:  # noqa: BLE001
            self._reset_if_nogroup(exc)
            logger.warning(
                "queue.read_failed",
                extra={"event": "queue.read_failed", "error": safe_error(exc)},
            )
            raise QueueUnavailable(str(exc)) from exc
        # XREADGROUP replies with [(stream_name, [(entry_id, fields)])].
        for _stream_name, entries in streams or []:
            pair = self._first_entry(entries)
            if pair is not None:
                return pair
        return None

    async def ack(self, entry_id: str) -> None:
        """Mark an entry as finished."""
        try:
            await self._redis.xack(_QUEUE_STREAM, self._group, entry_id)
        except Exception as exc:  # noqa: BLE001
            self._reset_if_nogroup(exc)
            logger.warning(
                "queue.ack_failed",
                extra={"event": "queue.ack_failed", "error": safe_error(exc)},
            )

    async def pending(self) -> int:
        """Count entries that were taken but never acknowledged."""
        try:
            result = await self._redis.xpending(_QUEUE_STREAM, self._group)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "queue.pending_failed",
                extra={"event": "queue.pending_failed", "error": safe_error(exc)},
            )
            return 0
        if isinstance(result, dict):
            return int(result.get("pending") or 0)
        if isinstance(result, (list, tuple)) and result:
            return int(result[0] or 0)
        return 0

    async def entries(self) -> list[QueuedRun]:
        """Return the queued runs in order, for inspection and tests."""
        entries = await self._redis.xrange(_QUEUE_STREAM)
        runs: list[QueuedRun] = []
        for _entry_id, fields in entries or []:
            work = QueuedRun.from_fields(fields)
            if work is not None:
                runs.append(work)
        return runs

    @staticmethod
    def _first_entry(entries: Any) -> tuple[str, QueuedRun | None] | None:
        """Pull the first ``(entry_id, work)`` pair out of a list of entries."""
        for entry in entries or []:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            entry_id, fields = entry[0], entry[1]
            if not isinstance(fields, dict):
                return (str(entry_id), None)
            return (str(entry_id), QueuedRun.from_fields(fields))
        return None


def queue_from_app(request: Any) -> RemediationQueue | None:
    """Build the queue from the app state, or ``None`` when it is not set up."""
    queue = getattr(request.app.state, "remediation_queue", None)
    if not isinstance(queue, RemediationQueue):
        return None
    return queue


async def enqueue_run_for_worker(
    request: Any,
    incident_id: str,
    run_id: str,
    *,
    resume: bool = False,
    restart: bool = False,
) -> str:
    """Hand a run to the worker queue.

    A run that cannot be queued is rejected with 503 rather than run inline: an
    inline run would hold the request's database connection for the whole
    pipeline, which is exactly what the queue exists to avoid.
    """
    from fastapi import HTTPException, status

    queue = queue_from_app(request)
    if queue is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation queue is not available",
        )
    try:
        return await queue.enqueue(
            QueuedRun(
                incident_id=incident_id,
                run_id=run_id,
                resume=resume,
                restart=restart,
            )
        )
    except QueueUnavailable as exc:
        logger.warning(
            "queue.enqueue_failed",
            extra={
                "event": "queue.enqueue_failed",
                "incident_id": incident_id,
                "run_id": run_id,
                "error": safe_error(exc),
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Remediation queue is unavailable; retry later",
        ) from exc


async def run_queue_worker(
    queue: RemediationQueue,
    runner: Any,
    *,
    stop: asyncio.Event,
    poll_interval: float = 1.0,
    error_backoff: float = 5.0,
    max_concurrent: int = 2,
) -> None:
    """Consume queued runs until ``stop`` is set.

    Each run is executed by ``runner(incident_id, run_id, resume=..., restart=...)``
    and acknowledged afterwards unless the runner returns ``False`` because
    another worker already holds the distributed lock. A failure never stops the
    worker: the entry is still acknowledged so a broken run cannot block the
    queue forever, and the run's own failure is recorded in the database.

    Runs are dispatched concurrently, up to ``max_concurrent``: a run takes
    minutes, and one workspace's slow run must not hold every other workspace's
    queued work behind it.
    """
    slots = asyncio.Semaphore(max(1, max_concurrent))
    tasks: set[asyncio.Task[None]] = set()
    task_entries: dict[asyncio.Task[None], str] = {}
    in_flight: set[str] = set()

    async def _wait(seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)

    async def _run_one(entry_id: str, work: QueuedRun) -> None:
        try:
            result = await runner(
                work.incident_id,
                work.run_id,
                resume=work.resume,
                restart=work.restart,
            )
        except asyncio.CancelledError:
            # Shutting down mid-run: leave the entry pending so another worker
            # re-claims it. Acknowledging here would silently drop the run.
            raise
        except Exception as exc:  # noqa: BLE001 - one bad run must not stop the worker
            logger.warning(
                "queue.run_failed",
                extra={
                    "event": "queue.run_failed",
                    "incident_id": work.incident_id,
                    "run_id": work.run_id,
                    "error": safe_error(exc),
                },
            )
        else:
            if result is False:
                return
        await queue.ack(entry_id)

    def _run_done(task: asyncio.Task[None]) -> None:
        tasks.discard(task)
        entry_id = task_entries.pop(task, None)
        if entry_id is not None:
            in_flight.discard(entry_id)
        slots.release()

    try:
        while not stop.is_set():
            await slots.acquire()
            if stop.is_set():
                slots.release()
                break
            try:
                claimed = await queue.claim()
            except Exception as exc:  # noqa: BLE001 - the worker must survive Redis errors
                slots.release()
                logger.warning(
                    "queue.claim_error",
                    extra={"event": "queue.claim_error", "error": safe_error(exc)},
                )
                await _wait(error_backoff)
                continue
            if claimed is None:
                slots.release()
                await _wait(poll_interval)
                continue
            entry_id, work = claimed
            if entry_id in in_flight:
                slots.release()
                continue
            if work is None or not work.incident_id or not work.run_id:
                await queue.ack(entry_id)
                slots.release()
                continue
            logger.info(
                "queue.run_started",
                extra={
                    "event": "queue.run_started",
                    "incident_id": work.incident_id,
                    "run_id": work.run_id,
                    "resume": work.resume,
                },
            )
            in_flight.add(entry_id)
            task = asyncio.create_task(_run_one(entry_id, work))
            tasks.add(task)
            task_entries[task] = entry_id
            task.add_done_callback(_run_done)
    finally:
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
