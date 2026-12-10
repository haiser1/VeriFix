import logging

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import inventory, orders
from app.models import (
    InventoryCheckRequest,
    InventoryCheckResult,
    OrderDraft,
    OrderResult,
    OrderTotal,
)
from app.observability import init_sentry

init_sentry()

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Orders & Billing API",
    version="1.4.2",
    description="Seeded demo target used by the VeriFix incident simulator.",
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    sentry_sdk.capture_exception(exc)
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "orders-api"}


@app.post("/api/orders", response_model=OrderResult, status_code=201)
def create_order_endpoint(request: OrderDraft) -> OrderResult:
    return orders.create_order(request)


@app.get("/api/orders/{order_id}/total", response_model=OrderTotal)
def order_total_endpoint(order_id: str, currency: str = "USD") -> OrderTotal:
    return orders.get_order_total(order_id, currency)


@app.post("/api/inventory/check", response_model=InventoryCheckResult)
def inventory_check_endpoint(request: InventoryCheckRequest) -> InventoryCheckResult:
    return inventory.check_inventory(request.items)
