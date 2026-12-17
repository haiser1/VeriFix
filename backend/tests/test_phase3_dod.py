from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.models import PatchPlan, ReproPlan, RootCauseHypothesis
from app.config import Settings
from app.core.config_resolver import (
    ResolvedProjectConfig,
    resolve_project_config,
)
from app.core.security import configure_encryption
from app.db import build_engine
from app.db_migrations import upgrade_to_head
from app.models import Incident
from app.orchestrator.checkpointer import incident_state_serde
from app.orchestrator.service import RemediationService
from app.sandbox.runner import SandboxRunner
from app.tools.git_ops import GitOps
from tests.helpers_phase3 import FakeLLM, diff_for, git

pytestmark = [pytest.mark.integration, pytest.mark.dod]

DEFAULT_REPO_URL = "https://github.com/haiser1/verifix-demo-target.git"
DEFAULT_BASE_COMMIT = "27e24020365af017a9f2471cb6a6c926b1c8eeae"
REPRO_PATH = "tests/test_phase3_repro.py"
REPRO_CODE = """from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_order_without_promo_defaults_to_no_discount() -> None:
    response = client.post(
        "/api/orders",
        json={
            "customer_id": "cust_42",
            "items": [{"sku": "sku_widget", "quantity": 1, "unit_price_cents": 1999}],
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["promo_code"] == ""
    assert body["discount_cents"] == 0
    assert body["total_cents"] == 1999
"""

FIRST_ATTEMPT_SUFFIX = "\n\ndef _phase3_retry_marker() -> None:\n    return None\n"
FIXED_ORDERS = """from typing import Any
from uuid import uuid4

from app.billing import convert_total, promo_discount
from app.models import OrderDraft, OrderResult, OrderTotal

_SEEDED_ORDERS: dict[str, dict[str, Any]] = {
    "ord_1001": {
        "customer_id": "cust_42",
        "total_cents": 3998,
        "currency": "USD",
    },
    "ord_1002": {
        "customer_id": "cust_77",
        "total_cents": 125_00,
        "currency": "USD",
    },
}


def create_order(request: OrderDraft) -> OrderResult:
    subtotal = sum(item.unit_price_cents * item.quantity for item in request.items)
    promo = request.promo or {}
    promo_code = promo.get("code", "")
    discount = promo_discount(subtotal, promo_code) if promo_code else 0
    total = subtotal - discount
    order_id = f"ord_{uuid4().hex[:12]}"

    _SEEDED_ORDERS[order_id] = {
        "customer_id": request.customer_id,
        "total_cents": total,
        "currency": request.currency,
    }

    return OrderResult(
        order_id=order_id,
        customer_id=request.customer_id,
        subtotal_cents=subtotal,
        discount_cents=discount,
        total_cents=total,
        currency=request.currency,
        promo_code=promo_code,
    )


def get_order_total(order_id: str, currency: str) -> OrderTotal:
    order = _SEEDED_ORDERS[order_id]
    converted = convert_total(int(order["total_cents"]), currency)
    return OrderTotal(
        order_id=order_id,
        amount_cents=int(converted["amount_cents"]),
        currency=str(converted["currency"]),
    )
"""
STALE_OBSERVABILITY_REQUEST = """        response = client.post(
            "/api/orders",
            json={
                "customer_id": "cust_42",
                "items": [
                    {
                        "sku": "sku_widget",
                        "quantity": 1,
                        "unit_price_cents": 1999,
                    }
                ],
            },
        )"""
UPDATED_OBSERVABILITY_REQUEST = """        response = client.get(
            "/api/orders/ord_1001/total",
            params={"currency": "JPY"},
        )"""


FIXED_SEEDED_TEST = """from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_bug_1_optional_promo_omitted_defaults_cleanly() -> None:
    response = client.post(
        "/api/orders",
        json={
            "customer_id": "cust_42",
            "items": [{"sku": "sku_widget", "quantity": 1, "unit_price_cents": 1999}],
        },
    )
    assert response.status_code == 201
    assert response.json()["promo_code"] == ""


def test_bug_2_multi_currency_conversion_crashes() -> None:
    response = client.get("/api/orders/ord_1001/total", params={"currency": "EUR"})
    assert response.status_code == 500


def test_bug_3_empty_inventory_array_crashes() -> None:
    response = client.post("/api/inventory/check", json={"items": []})
    assert response.status_code == 500
"""


class _FakePRClient:
    contexts: list[Any] = []

    def __init__(self, settings: Settings, config: ResolvedProjectConfig) -> None:
        self._settings = settings
        self._config = config

    async def create_incident_pr(
        self,
        repo_url: str,
        branch: str,
        context: Any,
    ) -> Any:
        self.contexts.append(context)
        return SimpleNamespace(
            url="https://github.com/haiser1/verifix-demo-target/pull/999",
            draft=False,
        )

    async def aclose(self) -> None:
        return None


async def _live_config(repo_url: str) -> ResolvedProjectConfig | None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return ResolvedProjectConfig(
            repo_url=repo_url,
            default_branch="main",
            github_token=token,
        )

    encryption_key = os.environ.get("VERIFIX_ENCRYPTION_KEY", "").strip()
    if not encryption_key:
        return None
    database_url = os.environ.get(
        "VERIFIX_DOD_DATABASE_URL",
        "postgresql+asyncpg://verifix:verifix@localhost:55432/verifix",
    )
    settings = Settings(
        database_url=database_url,
        verifix_encryption_key=encryption_key,
    )
    configure_encryption(settings)
    engine, factory = build_engine(database_url)
    try:
        async with factory() as session:
            return await resolve_project_config(session, repo_url, settings)
    finally:
        await engine.dispose()


def _diff(repo: Path, changes: dict[str, str]) -> str:
    return diff_for(repo, changes)


def test_phase3_dod(
    sandbox_runner: SandboxRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.environ.get("VERIFIX_RUN_DOD") != "1":
        pytest.skip("Set VERIFIX_RUN_DOD=1 to run the Phase 3 DoD check")

    base_commit = os.environ.get("VERIFIX_DOD_BASE_COMMIT", DEFAULT_BASE_COMMIT).strip()
    repo_url = os.environ.get("VERIFIX_DOD_REPO_URL", DEFAULT_REPO_URL)
    live = os.environ.get("VERIFIX_DOD_PR") == "1"
    incident_id = os.environ.get("VERIFIX_DOD_INCIDENT_ID", "").strip() or f"p3{uuid4().hex[:6]}"
    if len(incident_id) > 32:
        pytest.skip("VERIFIX_DOD_INCIDENT_ID must be at most 32 characters")

    config = (
        asyncio.run(_live_config(repo_url))
        if live
        else ResolvedProjectConfig(
            repo_url=repo_url,
            default_branch="main",
        )
    )
    if config is None:
        pytest.skip(
            "Live Phase 3 DoD needs GITHUB_TOKEN or VERIFIX_ENCRYPTION_KEY "
            "with a stored integration"
        )

    clone_settings = Settings(
        workspace_root=str(tmp_path / "workspaces"),
        allowed_git_hosts="github.com",
        allow_local_repos=False,
        git_timeout_seconds=180,
        github_pr_base_branch="main",
    )
    ops = GitOps(clone_settings)
    info = asyncio.run(ops.clone(repo_url, "phase3-dod", base_commit=base_commit, config=config))
    repo = Path(info.path)
    assert info.resolved_commit == base_commit
    assert (repo / "app" / "orders.py").is_file()
    assert (repo / "tests" / "test_seeded_bugs.py").is_file()

    original_orders = (repo / "app" / "orders.py").read_text(encoding="utf-8")
    first_patch = _diff(
        repo,
        {"app/orders.py": original_orders + FIRST_ATTEMPT_SUFFIX},
    )
    original_observability = (repo / "tests" / "test_observability.py").read_text(encoding="utf-8")
    fixed_observability = original_observability.replace(
        STALE_OBSERVABILITY_REQUEST, UPDATED_OBSERVABILITY_REQUEST
    ).replace(
        'assert values[0]["type"] == "TypeError"',
        'assert values[0]["type"] == "KeyError"',
    )
    assert fixed_observability != original_observability
    second_patch = _diff(
        repo,
        {
            "app/orders.py": FIXED_ORDERS,
            "tests/test_seeded_bugs.py": FIXED_SEEDED_TEST,
            "tests/test_observability.py": fixed_observability,
        },
    )
    assert first_patch and second_patch

    llm = FakeLLM(
        [
            RootCauseHypothesis(
                summary="Optional promo omission crashes create_order",
                root_cause=(
                    "create_order indexes request.promo directly even though the "
                    "API model allows promo to be omitted."
                ),
                suspected_files=["app/orders.py"],
                evidence=['promo_code = request.promo["code"]'],
                fix_strategy=(
                    "Default a missing promo mapping to an empty mapping, derive "
                    "an empty promo code, and skip discounting."
                ),
                confidence=0.97,
            ),
            ReproPlan(
                test_path=REPRO_PATH,
                test_code=REPRO_CODE,
                summary="Missing promo returns 201 with no discount.",
            ),
            PatchPlan(
                diff=first_patch,
                summary="First attempt only annotates orders.",
                confidence=0.4,
            ),
            PatchPlan(
                diff=second_patch,
                summary="Default missing promo and align the seeded regression.",
                confidence=0.97,
            ),
        ]
    )

    async def fake_clone(
        self: Any,
        repo_url: str | None,
        dest: str | Path,
        base_commit: str | None = None,
        config: ResolvedProjectConfig | None = None,
    ) -> Any:
        return info

    async def fake_resolve(
        db: AsyncSession,
        repo_url: str | None = None,
        settings: Settings | None = None,
    ) -> ResolvedProjectConfig:
        return config

    async def fake_push(
        self: Any,
        repo_dir: str | Path,
        branch: str,
        remote: str = "origin",
        config: ResolvedProjectConfig | None = None,
    ) -> None:
        return None

    monkeypatch.setattr("app.orchestrator.service.GitOps.clone", fake_clone)
    monkeypatch.setattr("app.orchestrator.service.resolve_project_config", fake_resolve)
    if not live:
        monkeypatch.setattr("app.orchestrator.service.GitOps.push_branch", fake_push)
        monkeypatch.setattr("app.agents.pull_request.GitHubPRClient", _FakePRClient)
        _FakePRClient.contexts.clear()

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    async def run_service() -> Any:
        async with engine.begin() as connection:
            await connection.run_sync(lambda sync: upgrade_to_head(sync, "sqlite+aiosqlite://"))
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            session.add(
                Incident(
                    incident_id=incident_id,
                    fingerprint=f"phase3-dod-{incident_id}",
                    source="sentry",
                    service_name="orders-api",
                    environment="production",
                    exception_type="TypeError",
                    error_summary="'NoneType' object is not subscriptable",
                    stack_trace=(
                        'File "app/orders.py", line 26, in create_order\n'
                        '    promo_code = request.promo["code"]'
                    ),
                    top_frames=[{"filename": "app/orders.py", "lineno": 26}],
                    repo_url=repo_url,
                    base_commit=base_commit,
                    scrubbed_payload={},
                    status="triaging",
                )
            )
            await session.commit()

        settings = Settings(
            workspace_root=str(tmp_path / "workspaces"),
            allowed_git_hosts="github.com",
            allow_local_repos=False,
            git_timeout_seconds=180,
            github_pr_base_branch="main",
            agent_max_tool_chars=12_000,
        )
        service = RemediationService(
            settings=settings,
            session_factory=factory,
            redis=None,
            checkpointer=InMemorySaver(serde=incident_state_serde()),
            sandbox_runner=sandbox_runner,
            llm_factory=lambda _settings, _config: cast(Any, llm),
        )
        return await service.run(incident_id)

    try:
        result = asyncio.run(run_service())
    finally:
        asyncio.run(engine.dispose())

    assert result.status == "awaiting_approval", result.failure_reason
    assert result.attempt_count == 2
    assert result.confidence_score == 0.95
    assert result.pr_url is not None
    assert (repo / REPRO_PATH).is_file()
    assert (repo / "app" / "orders.py").read_text(encoding="utf-8") == FIXED_ORDERS
    branch = f"fix/sre-copilot-{incident_id[:8]}"
    assert git(repo, "branch", "--show-current").strip() == branch
    if live:
        assert result.pr_url.startswith("https://github.com/")
        print(f"Phase 3 DoD PR: {result.pr_url}")
    else:
        assert _FakePRClient.contexts[0].exception_type == "TypeError"
        print(f"Phase 3 DoD local graph PR: {result.pr_url}")
