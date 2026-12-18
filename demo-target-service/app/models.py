from pydantic import BaseModel, Field


class OrderItem(BaseModel):
    sku: str
    quantity: int = Field(gt=0)
    unit_price_cents: int = Field(gt=0)


class OrderDraft(BaseModel):
    customer_id: str
    items: list[OrderItem]
    promo: dict[str, str] | None = None
    currency: str = "USD"


class OrderResult(BaseModel):
    order_id: str
    customer_id: str
    subtotal_cents: int
    discount_cents: int
    total_cents: int
    currency: str
    promo_code: str


class OrderTotal(BaseModel):
    order_id: str
    amount_cents: int
    currency: str


class InventoryItem(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


class InventoryCheckRequest(BaseModel):
    items: list[InventoryItem]


class InventoryCheckResult(BaseModel):
    checked_sku: str
    requested_quantity: int
    available: bool


class ShippingQuote(BaseModel):
    zone: str
    subtotal_cents: int
    shipping_cents: int


class CustomerContact(BaseModel):
    customer_id: str
    email: str


class RefundQuoteRequest(BaseModel):
    order_id: str
    amount_cents: int = Field(gt=0)
    installments: int = 1


class RefundQuote(BaseModel):
    order_id: str
    amount_cents: int
    installments: int
    per_installment_cents: int
