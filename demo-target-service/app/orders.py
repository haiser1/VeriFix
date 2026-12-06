from typing import Any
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
    promo_code = request.promo["code"]
    discount = promo_discount(subtotal, promo_code)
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
