from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fakeredis.aioredis import FakeRedis

from app.orchestrator.queue import (
    QueuedRun,
    QueueUnavailable,
    RemediationQueue,
    run_queue_worker,
)


class _BrokenRedis:
    """A Redis stand-in whose queue commands always fail."""

    async def xgroup_create(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")

    async def xadd(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")

    async def xautoclaim(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")

    async def xreadgroup(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")

    async def xack(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")

    async def xpending(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("redis unavailable")


@pytest.mark.asyncio
async def test_enqueue_then_claim_round_trips_the_work() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1")

    await queue.enqueue(QueuedRun("incident-1", "run-1", resume=True, restart=False))
    claimed = await queue.claim()

    assert claimed is not None
    entry_id, work = claimed
    assert entry_id
    assert work == QueuedRun("incident-1", "run-1", resume=True, restart=False)
    await redis.aclose()


@pytest.mark.asyncio
async def test_claim_returns_none_when_the_queue_is_empty() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)

    assert await queue.claim() is None
    await redis.aclose()


@pytest.mark.asyncio
async def test_enqueue_raises_queue_unavailable_when_redis_fails() -> None:
    queue = RemediationQueue(_BrokenRedis(), group="g", consumer="c1")

    with pytest.raises(QueueUnavailable):
        await queue.enqueue(QueuedRun("incident-1", "run-1"))


@pytest.mark.asyncio
async def test_worker_runs_queued_work_and_acknowledges_it() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.enqueue(QueuedRun("incident-1", "run-1", resume=True))
    seen: list[tuple[str, str, bool, bool]] = []
    stop = asyncio.Event()

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> None:
        seen.append((incident_id, run_id, resume, restart))
        stop.set()

    await asyncio.wait_for(
        run_queue_worker(queue, runner, stop=stop, poll_interval=0.01),
        timeout=5,
    )

    assert seen == [("incident-1", "run-1", True, False)]
    assert await queue.pending() == 0
    await redis.aclose()


@pytest.mark.asyncio
async def test_worker_survives_a_failing_run_and_still_acknowledges() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.enqueue(QueuedRun("incident-1", "run-1"))
    stop = asyncio.Event()

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> None:
        stop.set()
        raise RuntimeError("pipeline exploded")

    await asyncio.wait_for(
        run_queue_worker(queue, runner, stop=stop, poll_interval=0.01),
        timeout=5,
    )

    # The failed entry is acknowledged so it cannot block the queue forever.
    assert await queue.pending() == 0
    await redis.aclose()


@pytest.mark.asyncio
async def test_worker_does_not_hold_queued_runs_behind_a_slow_run() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.enqueue(QueuedRun("incident-1", "run-1"))
    await queue.enqueue(QueuedRun("incident-2", "run-2"))
    stop = asyncio.Event()
    release = asyncio.Event()
    started: list[str] = []
    both_started = asyncio.Event()

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> None:
        started.append(run_id)
        if len(started) == 2:
            both_started.set()
        if run_id == "run-1":
            await release.wait()
        stop.set()

    task = asyncio.create_task(
        run_queue_worker(queue, runner, stop=stop, poll_interval=0.01, max_concurrent=2)
    )
    await asyncio.wait_for(both_started.wait(), timeout=5)
    release.set()
    await asyncio.wait_for(task, timeout=5)

    assert set(started) == {"run-1", "run-2"}
    assert await queue.pending() == 0
    await redis.aclose()


@pytest.mark.asyncio
async def test_worker_stops_without_acknowledging_an_interrupted_run() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.enqueue(QueuedRun("incident-1", "run-1"))
    stop = asyncio.Event()
    started = asyncio.Event()

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> None:
        started.set()
        await asyncio.sleep(30)

    task = asyncio.create_task(run_queue_worker(queue, runner, stop=stop, poll_interval=0.01))
    await asyncio.wait_for(started.wait(), timeout=5)
    stop.set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The entry stays pending so a surviving worker re-claims the run.
    assert await queue.pending() == 1
    await redis.aclose()


@pytest.mark.asyncio
async def test_worker_skips_ack_when_runner_returns_false() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.enqueue(QueuedRun("incident-1", "run-1"))
    stop = asyncio.Event()

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> bool:
        stop.set()
        return False

    await asyncio.wait_for(
        run_queue_worker(queue, runner, stop=stop, poll_interval=0.01),
        timeout=5,
    )

    assert await queue.pending() == 1
    await redis.aclose()


@pytest.mark.asyncio
async def test_worker_does_not_double_run_or_ack_an_in_flight_entry() -> None:
    class _ReclaimingQueue:
        def __init__(self) -> None:
            self.responses: list[tuple[str, QueuedRun | None]] = [
                ("1-0", QueuedRun("incident-1", "run-1")),
                ("1-0", QueuedRun("incident-1", "run-1")),
            ]
            self.claims = 0
            self.acks: list[str] = []

        async def claim(self) -> tuple[str, QueuedRun | None] | None:
            self.claims += 1
            if self.responses:
                return self.responses.pop(0)
            return None

        async def ack(self, entry_id: str) -> None:
            self.acks.append(entry_id)

    queue = _ReclaimingQueue()
    stop = asyncio.Event()
    release = asyncio.Event()
    started = asyncio.Event()
    calls: list[str] = []

    async def runner(
        incident_id: str,
        run_id: str,
        *,
        resume: bool = False,
        restart: bool = False,
    ) -> None:
        calls.append(run_id)
        started.set()
        await release.wait()

    task = asyncio.create_task(
        run_queue_worker(
            queue,  # type: ignore[arg-type]
            runner,
            stop=stop,
            poll_interval=0.01,
            max_concurrent=2,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        for _ in range(100):
            if queue.claims >= 2:
                break
            await asyncio.sleep(0.01)
        assert queue.claims >= 2
        assert calls == ["run-1"]
        assert queue.acks == []
    finally:
        release.set()
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    assert queue.acks == ["1-0"]


@pytest.mark.asyncio
async def test_entries_lists_queued_work_in_order() -> None:
    redis = FakeRedis(decode_responses=True)
    queue = RemediationQueue(redis, group="g", consumer="c1")
    await queue.enqueue(QueuedRun("incident-1", "run-1"))
    await queue.enqueue(QueuedRun("incident-2", "run-2", restart=True))

    runs = await queue.entries()

    assert [(run.incident_id, run.run_id, run.restart) for run in runs] == [
        ("incident-1", "run-1", False),
        ("incident-2", "run-2", True),
    ]
    await redis.aclose()


def test_queued_run_from_fields_rejects_incomplete_entries() -> None:
    assert QueuedRun.from_fields({"incident_id": "", "run_id": "run-1"}) is None
    assert QueuedRun.from_fields({"incident_id": "incident-1"}) is None
    assert QueuedRun.from_fields({"incident_id": "incident-1", "run_id": "run-1"}) == QueuedRun(
        "incident-1", "run-1"
    )


class _CountingRedis(FakeRedis):
    """FakeRedis that counts the commands a poll costs."""

    def __init__(self) -> None:
        super().__init__(decode_responses=True)
        self.commands: list[str] = []

    async def xautoclaim(self, *args: Any, **kwargs: Any) -> Any:
        self.commands.append("xautoclaim")
        return await super().xautoclaim(*args, **kwargs)

    async def xreadgroup(self, *args: Any, **kwargs: Any) -> Any:
        self.commands.append("xreadgroup")
        return await super().xreadgroup(*args, **kwargs)

    async def xgroup_create(self, *args: Any, **kwargs: Any) -> Any:
        self.commands.append("xgroup_create")
        return await super().xgroup_create(*args, **kwargs)


@pytest.mark.asyncio
async def test_idle_polling_does_not_claim_on_every_read() -> None:
    redis = _CountingRedis()
    queue = RemediationQueue(
        redis, group="g", consumer="c1", block_ms=1, claim_interval_seconds=3600
    )

    await queue.claim()
    await queue.claim()
    await queue.claim()

    # Only the first poll looks for abandoned work, and the group is created
    # once, so an idle worker costs one command per poll.
    assert redis.commands.count("xautoclaim") == 1
    assert redis.commands.count("xgroup_create") == 1
    assert redis.commands.count("xreadgroup") == 3
    await redis.aclose()


class _NoGroupOnceRedis(_CountingRedis):
    def __init__(self) -> None:
        super().__init__()
        self.fail_read = True

    async def xreadgroup(self, *args: Any, **kwargs: Any) -> Any:
        self.commands.append("xreadgroup")
        if self.fail_read:
            self.fail_read = False
            raise RuntimeError("NOGROUP No such key 'verifix:remediation:queue'")
        return await FakeRedis.xreadgroup(self, *args, **kwargs)


@pytest.mark.asyncio
async def test_nogroup_resets_group_ready_so_next_call_recreates_group() -> None:
    redis = _NoGroupOnceRedis()
    queue = RemediationQueue(redis, group="g", consumer="c1", block_ms=1)
    await queue.ensure_group()
    assert queue._group_ready is True

    with pytest.raises(QueueUnavailable):
        await queue.claim()

    assert queue._group_ready is False
    assert await queue.claim() is None
    assert queue._group_ready is True
    assert redis.commands.count("xgroup_create") == 2
    await redis.aclose()


def test_reset_if_nogroup_only_matches_nogroup_errors() -> None:
    queue = RemediationQueue(_BrokenRedis(), group="g", consumer="c1")
    queue._group_ready = True

    queue._reset_if_nogroup(RuntimeError("connection reset"))
    assert queue._group_ready is True

    queue._reset_if_nogroup(RuntimeError("NOGROUP No such key"))
    assert queue._group_ready is False
