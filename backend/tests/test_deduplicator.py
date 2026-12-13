from __future__ import annotations

from fakeredis.aioredis import FakeRedis

from app.ingestion.deduplicator import (
    Deduplicator,
    compute_fingerprint,
    normalize_filename,
)
from app.schemas import Frame


def test_normalize_filename_strips_absolute_prefixes() -> None:
    assert normalize_filename("/srv/orders/app/orders.py") == "app/orders.py"
    assert normalize_filename(r"C:\srv\orders\app\orders.py") == "app/orders.py"
    assert normalize_filename("./app/billing.py") == "app/billing.py"
    assert (
        normalize_filename("/usr/lib/python3.12/site-packages/starlette/routing.py")
        == "starlette/routing.py"
    )


def test_fingerprint_is_stable_and_frame_sensitive() -> None:
    frames = [
        Frame(filename="app/main.py", function="endpoint", lineno=10),
        Frame(filename="app/orders.py", function="create_order", lineno=42),
        Frame(filename="app/billing.py", function="apply_promo", lineno=77),
    ]

    first = compute_fingerprint("TypeError", frames, fallback="POST /api/orders")
    second = compute_fingerprint("TypeError", frames, fallback="a different route")
    assert first == second
    assert len(first) == 64

    changed = [
        frames[0],
        frames[1],
        Frame(filename="app/billing.py", function="apply_promo", lineno=80),
    ]
    assert compute_fingerprint("TypeError", changed) != first
    assert compute_fingerprint("KeyError", frames) != first


def test_fingerprint_falls_back_when_no_frames() -> None:
    first = compute_fingerprint("KeyError", [], fallback="app.orders.create_order")
    second = compute_fingerprint("KeyError", [], fallback="app.orders.create_order")
    assert first == second
    assert len(first) == 64


async def test_setnx_window_and_binding() -> None:
    redis_client = FakeRedis(decode_responses=True)
    try:
        dedup = Deduplicator(redis_client, ttl_seconds=900)
        fingerprint = "f" * 64

        assert await dedup.acquire(fingerprint) is True
        assert await dedup.acquire(fingerprint) is False
        assert await dedup.get_incident_id(fingerprint) is None

        await dedup.bind(fingerprint, "incident-123")
        assert await dedup.get_incident_id(fingerprint) == "incident-123"

        ttl = await redis_client.ttl(dedup.key(fingerprint))
        assert 0 < ttl <= 900
    finally:
        await redis_client.aclose()
