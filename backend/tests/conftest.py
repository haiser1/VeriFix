from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import docker
import httpx
import pytest
import pytest_asyncio
from docker.errors import DockerException, ImageNotFound
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import SessionFactory
from app.db_migrations import upgrade_to_head
from app.main import create_app
from app.models import (  # noqa: F401 - register ORM mappings
    Incident,
    LlmIntegration,
    NotificationIntegration,
    ObservabilityIntegration,
    Project,
    VcsIntegration,
)
from app.sandbox.runner import SandboxRunner

IMAGES_DIR = Path(__file__).parent / "fixtures" / "images"
ECOSYSTEM_IMAGES = ("python", "node", "go", "rust", "java")

SAMPLE_STACK = (
    "Traceback (most recent call last):\n"
    '  File "app/main.py", line 18, in create_order_endpoint\n'
    "    return orders.create_order(request)\n"
    '  File "app/orders.py", line 42, in create_order\n'
    '    promo_code = request.promo["code"]\n'
    '  File "app/billing.py", line 77, in apply_promo\n'
    "    return _percentage(subtotal, promo_code)\n"
    "TypeError: 'NoneType' object is not subscriptable"
)

SENTRY_SECRETS = {
    "email": "alice.customer@example.com",
    "password": "SuperSecret!42",
    "database_password": "db-passw0rd",
    "api_key": "sk_live_4f9a8b7c6d5e",
    "github_token": "ghp_1234567890abcdefghijklmnopqrstuvwx",
    "jwt": (
        "eyJhbGciOiJIUzI1NiJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    ),
}


def make_sentry_payload() -> dict[str, Any]:
    secrets = SENTRY_SECRETS
    return {
        "action": "created",
        "data": {
            "event": {
                "event_id": "a" * 32,
                "timestamp": "2026-12-07T10:15:30Z",
                "platform": "python",
                "level": "error",
                "culprit": "app.orders.create_order",
                "transaction": "POST /api/orders",
                "environment": "production",
                "release": "orders-api@1.4.2",
                "exception": {
                    "values": [
                        {
                            "type": "TypeError",
                            "value": "'NoneType' object is not subscriptable",
                            "stacktrace": {
                                "frames": [
                                    {
                                        "filename": "app/main.py",
                                        "function": "create_order_endpoint",
                                        "lineno": 18,
                                        "in_app": True,
                                        "context_line": "return orders.create_order(request)",
                                    },
                                    {
                                        "filename": "app/orders.py",
                                        "function": "create_order",
                                        "lineno": 42,
                                        "in_app": True,
                                        "context_line": 'promo_code = request.promo["code"]',
                                    },
                                    {
                                        "filename": "app/billing.py",
                                        "function": "apply_promo",
                                        "lineno": 77,
                                        "in_app": True,
                                        "context_line": "return _percentage(subtotal, promo_code)",
                                    },
                                ]
                            },
                        }
                    ]
                },
                "tags": {
                    "service": "orders-api",
                    "environment": "production",
                    "api_key": secrets["api_key"],
                },
                "contexts": {
                    "trace": {
                        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
                        "span_id": "00f067aa0ba902b7",
                    }
                },
                "request": {
                    "url": "http://orders-api:8001/api/orders",
                    "method": "POST",
                    "headers": {
                        "Authorization": f"Bearer {secrets['jwt']}",
                        "X-Api-Key": secrets["api_key"],
                    },
                    "data": {
                        "email": secrets["email"],
                        "password": secrets["password"],
                    },
                },
                "user": {"email": secrets["email"]},
                "extra": {
                    "database_url": (
                        "postgresql://orders:"
                        f"{secrets['database_password']}@db.internal:5432/orders"
                    ),
                    "github_token": secrets["github_token"],
                    "jwt": secrets["jwt"],
                },
            }
        },
    }


def make_otel_payload() -> dict[str, Any]:
    start = datetime(2026, 12, 7, 10, 15, 30, tzinfo=UTC)
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": "orders-api"},
                        },
                        {
                            "key": "deployment.environment",
                            "value": {"stringValue": "production"},
                        },
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "opentelemetry.instrumentation.fastapi"},
                        "spans": [
                            {
                                "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
                                "spanId": "00f067aa0ba902b7",
                                "name": "POST /api/orders",
                                "startTimeUnixNano": str(int(start.timestamp() * 1_000_000_000)),
                                "status": {"code": 2, "message": "TypeError"},
                                "events": [
                                    {
                                        "name": "exception",
                                        "attributes": [
                                            {
                                                "key": "exception.type",
                                                "value": {"stringValue": "TypeError"},
                                            },
                                            {
                                                "key": "exception.message",
                                                "value": {
                                                    "stringValue": (
                                                        "'NoneType' object is not subscriptable"
                                                    )
                                                },
                                            },
                                            {
                                                "key": "exception.stacktrace",
                                                "value": {"stringValue": SAMPLE_STACK},
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }


@pytest.fixture
def sentry_payload() -> dict[str, Any]:
    return make_sentry_payload()


@pytest.fixture
def otel_payload() -> dict[str, Any]:
    return make_otel_payload()


@pytest_asyncio.fixture
async def test_app() -> AsyncIterator[FastAPI]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: upgrade_to_head(sync, "sqlite+aiosqlite://"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    fake_redis = FakeRedis(decode_responses=True)
    settings = Settings(
        database_url="sqlite+aiosqlite://",
        redis_url="redis://fake:6379/0",
        webhook_api_key=None,
        run_migrations_on_startup=False,
    )
    application = create_app(
        settings=settings,
        session_factory=factory,
        redis_client=fake_redis,
    )
    try:
        yield application
    finally:
        await fake_redis.aclose()
        await engine.dispose()


@pytest.fixture
def session_factory(test_app: FastAPI) -> SessionFactory:
    factory: SessionFactory = test_app.state.session_factory
    return factory


@pytest_asyncio.fixture
async def client(test_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture(scope="session")
def docker_client() -> Iterator[Any]:
    try:
        client = docker.from_env()
        client.ping()
    except (DockerException, OSError) as exc:
        pytest.skip(f"Docker daemon unavailable: {exc}")
    yield client
    client.close()


@pytest.fixture(scope="session")
def sandbox_images(docker_client: Any) -> dict[str, str]:
    """Build one small image per ecosystem, reusing what the host already has."""
    images: dict[str, str] = {}
    for ecosystem in ECOSYSTEM_IMAGES:
        tag = f"verifix-fixture-{ecosystem}:latest"
        try:
            docker_client.images.get(tag)
        except ImageNotFound:
            docker_client.images.build(
                path=str(IMAGES_DIR / ecosystem),
                tag=tag,
                rm=True,
            )
        images[ecosystem] = tag
    return images


@pytest.fixture(scope="session")
def sandbox_settings() -> Settings:
    return Settings(
        sandbox_timeout_seconds=30,
        workspace_root="/tmp/verifix-tests",
    )


@pytest.fixture(scope="session")
def sandbox_runner(
    sandbox_settings: Settings,
    sandbox_images: dict[str, str],
    docker_client: Any,
) -> Iterator[SandboxRunner]:
    runner = SandboxRunner(
        sandbox_settings,
        sandbox_images["python"],
        client=docker_client,
    )
    yield runner


@pytest.fixture(scope="session")
def ecosystem_runners(
    sandbox_settings: Settings,
    sandbox_images: dict[str, str],
    docker_client: Any,
) -> Iterator[dict[str, SandboxRunner]]:
    """One runner per ecosystem image, each running as that image's own user."""
    runners = {
        ecosystem: SandboxRunner(
            sandbox_settings,
            sandbox_images[ecosystem],
            client=docker_client,
        )
        for ecosystem in ECOSYSTEM_IMAGES
    }
    yield runners
