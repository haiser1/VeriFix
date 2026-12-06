from decimal import Decimal

PROMO_PERCENTAGES: dict[str, int] = {
    "SAVE10": 10,
    "FLASH25": 25,
}

FX_RATES: dict[str, dict[str, float]] = {
    "USD": {"rate": 1.0, "regional_discount": 0.0},
    "EUR": {"rate": 0.92, "regional_discount": 0.03},
    "GBP": {"rate": 0.79, "regional_discount": 0.02},
}


def percentage_discount(amount_cents: int, percent: int) -> int:
    return amount_cents * percent // 100


def promo_discount(amount_cents: int, promo_code: str) -> int:
    return percentage_discount(amount_cents, PROMO_PERCENTAGES[promo_code])


def convert_total(amount_cents: int, currency: str) -> dict[str, int | str]:
    code = currency.upper()
    rates = FX_RATES[code]
    amount = Decimal(amount_cents)
    if code != "USD":
        amount = amount * (1 - rates["regional_discount"]) * rates["rate"]
    return {"amount_cents": int(amount), "currency": code}
