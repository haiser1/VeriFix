from app.models import ShippingQuote

SHIPPING_RATES_CENTS: dict[str, int] = {
    "US": 500,
    "EU": 900,
}
FREE_SHIPPING_THRESHOLD_CENTS = 5000


def quote_shipping(subtotal_cents: int, zone: str) -> ShippingQuote:
    shipping_cents = 0
    if subtotal_cents < FREE_SHIPPING_THRESHOLD_CENTS:
        shipping_cents = SHIPPING_RATES_CENTS[zone]
    return ShippingQuote(
        zone=zone,
        subtotal_cents=subtotal_cents,
        shipping_cents=shipping_cents,
    )
