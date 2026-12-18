import logging

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import customers, inventory, orders, refunds, shipping
from app.models import (
    CustomerContact,
    InventoryCheckRequest,
    InventoryCheckResult,
    OrderDraft,
    OrderResult,
    OrderTotal,
    RefundQuote,
    RefundQuoteRequest,
    ShippingQuote,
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


@app.get("/api/shipping/quote", response_model=ShippingQuote)
def shipping_quote_endpoint(subtotal_cents: int, zone: str = "US") -> ShippingQuote:
    return shipping.quote_shipping(subtotal_cents, zone)


@app.get("/api/customers/{customer_id}/contact", response_model=CustomerContact)
def customer_contact_endpoint(customer_id: str) -> CustomerContact:
    return customers.get_customer_contact(customer_id)


@app.post("/api/refunds/quote", response_model=RefundQuote)
def refund_quote_endpoint(request: RefundQuoteRequest) -> RefundQuote:
    return refunds.quote_refund(request)
