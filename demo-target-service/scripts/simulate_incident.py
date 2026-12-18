#!/usr/bin/env python3
"""Trigger the seeded demo bugs and emit Sentry / OTLP error payloads.

Examples:
    # All bugs, both payload formats, one occurrence each
    uv run python scripts/simulate_incident.py \
        --copilot-url http://localhost:8000 \
        --demo-url http://localhost:8001

    # Dedup acceptance check: 10 identical promo incidents
    uv run python scripts/simulate_incident.py \
        --scenario promo --source sentry --repeat 10
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

from app import customers, inventory, orders, refunds, shipping  # noqa: E402
from app.models import OrderDraft, RefundQuoteRequest  # noqa: E402

EMAIL = "alice.customer@example.com"
PASSWORD = "SuperSecret!42"
DATABASE_PASSWORD = "db-passw0rd"
API_KEY = "sk_live_4f9a8b7c6d5e"
GITHUB_TOKEN = "ghp_1234567890abcdefghijklmnopqrstuvwx"
JWT = (
    "eyJhbGciOiJIUzI1NiJ9."
    "eyJzdWIiOiJkZW1vLXVzZXIifQ."
    "5f8sVn3q7Yp2Lx9Kd4Wc1Rb6Ta0Mz8Nj"
)

PROMO_ORDER = {
    "customer_id": "cust_42",
    "items": [{"sku": "sku_widget", "quantity": 2, "unit_price_cents": 1999}],
}

INVENTORY_EMPTY = {"items": []}
SHIPPING_QUERY: dict[str, Any] = {"subtotal_cents": 1000, "zone": "APAC"}
REFUND_QUOTE: dict[str, Any] = {
    "order_id": "ord_1001",
    "amount_cents": 3998,
    "installments": 0,
}


@dataclass(frozen=True)
class TriggeredError:
    scenario: str
    transaction: str
    exception: BaseException


def trigger_promo_error() -> TriggeredError:
    request = OrderDraft.model_validate(PROMO_ORDER)
    try:
        orders.create_order(request)
    except Exception as exc:
        return TriggeredError("promo", "POST /api/orders", exc)
    raise RuntimeError("promo scenario unexpectedly succeeded")


def trigger_fx_error() -> TriggeredError:
    try:
        orders.get_order_total("ord_1001", "EUR")
    except Exception as exc:
        return TriggeredError("fx", "GET /api/orders/{order_id}/total", exc)
    raise RuntimeError("fx scenario unexpectedly succeeded")


def trigger_inventory_error() -> TriggeredError:
    try:
        inventory.check_inventory([])
    except Exception as exc:
        return TriggeredError("inventory", "POST /api/inventory/check", exc)
    raise RuntimeError("inventory scenario unexpectedly succeeded")


def trigger_shipping_error() -> TriggeredError:
    try:
        shipping.quote_shipping(
            SHIPPING_QUERY["subtotal_cents"], SHIPPING_QUERY["zone"]
        )
    except Exception as exc:
        return TriggeredError("shipping", "GET /api/shipping/quote", exc)
    raise RuntimeError("shipping scenario unexpectedly succeeded")


def trigger_customer_error() -> TriggeredError:
    try:
        customers.get_customer_contact("cust_77")
    except Exception as exc:
        return TriggeredError(
            "customer", "GET /api/customers/{customer_id}/contact", exc
        )
    raise RuntimeError("customer scenario unexpectedly succeeded")


def trigger_refund_error() -> TriggeredError:
    request = RefundQuoteRequest.model_validate(REFUND_QUOTE)
    try:
        refunds.quote_refund(request)
    except Exception as exc:
        return TriggeredError("refund", "POST /api/refunds/quote", exc)
    raise RuntimeError("refund scenario unexpectedly succeeded")


TRIGGERS = {
    "promo": trigger_promo_error,
    "fx": trigger_fx_error,
    "inventory": trigger_inventory_error,
    "shipping": trigger_shipping_error,
    "customer": trigger_customer_error,
    "refund": trigger_refund_error,
}


def _app_frames(exception: BaseException) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for summary in traceback.extract_tb(exception.__traceback__):
        path = Path(summary.filename)
        try:
            relative = path.resolve().relative_to(SERVICE_ROOT)
        except (OSError, ValueError):
            continue
        if not relative.parts or relative.parts[0] != "app":
            continue
        frames.append(
            {
                "filename": relative.as_posix(),
                "abs_path": str(path),
                "function": summary.name,
                "lineno": summary.lineno,
                "in_app": True,
                "context_line": (summary.line or "").strip(),
            }
        )
    if not frames:
        raise RuntimeError(f"Could not extract app frames for {exception!r}")
    return frames


def _stack_text(frames: list[dict[str, Any]], exception: BaseException) -> str:
    lines = ["Traceback (most recent call last):"]
    for frame in frames:
        lines.append(
            f'  File "{frame["filename"]}", line {frame["lineno"]}, '
            f'in {frame["function"]}'
        )
        if frame["context_line"]:
            lines.append(f"    {frame['context_line']}")
    lines.append(f"{type(exception).__name__}: {exception}")
    return "\n".join(lines)


def build_sentry_payload(triggered: TriggeredError) -> dict[str, Any]:
    frames = _app_frames(triggered.exception)
    trace_id = uuid4().hex
    return {
        "action": "created",
        "data": {
            "event": {
                "event_id": uuid4().hex,
                "timestamp": "2026-12-07T10:15:30Z",
                "platform": "python",
                "level": "error",
                "culprit": f"{frames[-1]['filename']}:{frames[-1]['function']}",
                "transaction": triggered.transaction,
                "environment": "production",
                "release": "orders-api@1.4.2",
                "exception": {
                    "values": [
                        {
                            "type": type(triggered.exception).__name__,
                            "value": str(triggered.exception),
                            "stacktrace": {"frames": frames},
                        }
                    ]
                },
                "tags": {
                    "service": "orders-api",
                    "environment": "production",
                    "api_key": API_KEY,
                },
                "contexts": {
                    "trace": {
                        "trace_id": trace_id,
                        "span_id": uuid4().hex[:16],
                    }
                },
                "request": {
                    "url": f"http://orders-api:8001{triggered.transaction}",
                    "method": triggered.transaction.split(" ", 1)[0],
                    "headers": {
                        "Authorization": f"Bearer {JWT}",
                        "X-Api-Key": API_KEY,
                    },
                    "data": {
                        "email": EMAIL,
                        "password": PASSWORD,
                    },
                },
                "user": {"email": EMAIL},
                "extra": {
                    "database_url": (
                        f"postgresql://orders:{DATABASE_PASSWORD}@db.internal:5432/orders"
                    ),
                    "github_token": GITHUB_TOKEN,
                    "jwt": JWT,
                },
            }
        },
    }


def build_otel_payload(triggered: TriggeredError) -> dict[str, Any]:
    frames = _app_frames(triggered.exception)
    now_ns = time.time_ns()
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
                                "traceId": uuid4().hex,
                                "spanId": uuid4().hex[:16],
                                "name": triggered.transaction,
                                "kind": 2,
                                "startTimeUnixNano": str(now_ns),
                                "endTimeUnixNano": str(now_ns + 1_000_000),
                                "status": {
                                    "code": 2,
                                    "message": str(triggered.exception),
                                },
                                "attributes": [
                                    {
                                        "key": "http.request.header.authorization",
                                        "value": {"stringValue": f"Bearer {JWT}"},
                                    },
                                    {
                                        "key": "db.connection.string",
                                        "value": {
                                            "stringValue": (
                                                f"postgresql://orders:{DATABASE_PASSWORD}"
                                                "@db.internal:5432/orders"
                                            )
                                        },
                                    },
                                ],
                                "events": [
                                    {
                                        "name": "exception",
                                        "timeUnixNano": str(now_ns),
                                        "attributes": [
                                            {
                                                "key": "exception.type",
                                                "value": {
                                                    "stringValue": type(
                                                        triggered.exception
                                                    ).__name__
                                                },
                                            },
                                            {
                                                "key": "exception.message",
                                                "value": {
                                                    "stringValue": str(triggered.exception)
                                                },
                                            },
                                            {
                                                "key": "exception.stacktrace",
                                                "value": {
                                                    "stringValue": _stack_text(
                                                        frames, triggered.exception
                                                    )
                                                },
                                            },
                                            {
                                                "key": "exception.escaped",
                                                "value": {"boolValue": True},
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


def live_check(demo_url: str, scenario: str) -> None:
    try:
        with httpx.Client(timeout=5.0) as client:
            if scenario == "promo":
                response = client.post(f"{demo_url}/api/orders", json=PROMO_ORDER)
            elif scenario == "fx":
                response = client.get(
                    f"{demo_url}/api/orders/ord_1001/total",
                    params={"currency": "EUR"},
                )
            elif scenario == "inventory":
                response = client.post(
                    f"{demo_url}/api/inventory/check", json=INVENTORY_EMPTY
                )
            elif scenario == "shipping":
                response = client.get(
                    f"{demo_url}/api/shipping/quote", params=SHIPPING_QUERY
                )
            elif scenario == "customer":
                response = client.get(f"{demo_url}/api/customers/cust_77/contact")
            else:
                response = client.post(
                    f"{demo_url}/api/refunds/quote", json=REFUND_QUOTE
                )
    except httpx.HTTPError as exc:
        print(f"warning: demo service unreachable at {demo_url}: {exc}")
        return

    if response.status_code >= 500:
        print(f"live demo check [{scenario}]: reproduced HTTP {response.status_code}")
    else:
        print(
            f"warning: seeded bug [{scenario}] did not reproduce "
            f"(HTTP {response.status_code})"
        )


def send_payload(
    client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    label: str,
    repeat: int,
    headers: dict[str, str],
) -> bool:
    ok = True
    for attempt in range(1, repeat + 1):
        response = client.post(url, json=payload, headers=headers)
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        print(f"[{label}] {attempt}/{repeat} HTTP {response.status_code}: {body}")
        if response.status_code >= 400:
            ok = False
    return ok


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copilot-url", default="http://localhost:8000")
    parser.add_argument("--demo-url", default="http://localhost:8001")
    parser.add_argument(
        "--scenario",
        choices=[
            "all",
            "promo",
            "fx",
            "inventory",
            "shipping",
            "customer",
            "refund",
        ],
        default="all",
    )
    parser.add_argument(
        "--source",
        choices=["both", "sentry", "otel"],
        default="both",
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--skip-demo-check", action="store_true")
    parser.add_argument("--api-key", default=os.environ.get("WEBHOOK_API_KEY", ""))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.repeat < 1:
        print("error: --repeat must be >= 1", file=sys.stderr)
        return 2

    scenario_names = (
        ["promo", "fx", "inventory", "shipping", "customer", "refund"]
        if args.scenario == "all"
        else [args.scenario]
    )
    ingest_url = f"{args.copilot_url.rstrip('/')}/api/v1/webhooks/ingest"
    headers = {"X-API-Key": args.api_key} if args.api_key else {}

    triggers: list[TriggeredError] = []
    for name in scenario_names:
        if not args.skip_demo_check:
            live_check(args.demo_url, name)
        triggers.append(TRIGGERS[name]())

    sources = ["sentry", "otel"] if args.source == "both" else [args.source]
    all_ok = True
    with httpx.Client(timeout=10.0) as client:
        for triggered in triggers:
            for source in sources:
                if source == "sentry":
                    payload = build_sentry_payload(triggered)
                else:
                    payload = build_otel_payload(triggered)
                all_ok = send_payload(
                    client,
                    ingest_url,
                    payload,
                    f"{triggered.scenario}/{source}",
                    args.repeat,
                    headers,
                ) and all_ok

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
