from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_create_order_with_promo_succeeds() -> None:
    response = client.post(
        "/api/orders",
        json={
            "customer_id": "cust_42",
            "items": [{"sku": "sku_widget", "quantity": 2, "unit_price_cents": 1999}],
            "promo": {"code": "SAVE10"},
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["subtotal_cents"] == 3998
    assert body["discount_cents"] == 399
    assert body["total_cents"] == 3599
    assert body["promo_code"] == "SAVE10"


def test_order_total_in_usd_is_unchanged() -> None:
    response = client.get("/api/orders/ord_1001/total", params={"currency": "USD"})
    assert response.status_code == 200
    assert response.json() == {
        "order_id": "ord_1001",
        "amount_cents": 3998,
        "currency": "USD",
    }


def test_inventory_check_with_item_succeeds() -> None:
    response = client.post(
        "/api/inventory/check",
        json={"items": [{"sku": "sku_widget", "quantity": 5}]},
    )
    assert response.status_code == 200
    assert response.json() == {
        "checked_sku": "sku_widget",
        "requested_quantity": 5,
        "available": True,
    }


def test_shipping_quote_in_us_succeeds() -> None:
    response = client.get(
        "/api/shipping/quote",
        params={"subtotal_cents": 1000, "zone": "US"},
    )
    assert response.status_code == 200
    assert response.json() == {
        "zone": "US",
        "subtotal_cents": 1000,
        "shipping_cents": 500,
    }


def test_customer_contact_with_email_succeeds() -> None:
    response = client.get("/api/customers/cust_42/contact")
    assert response.status_code == 200
    assert response.json() == {
        "customer_id": "cust_42",
        "email": "alice.customer@example.com",
    }


def test_refund_quote_split_succeeds() -> None:
    response = client.post(
        "/api/refunds/quote",
        json={"order_id": "ord_1001", "amount_cents": 3998, "installments": 2},
    )
    assert response.status_code == 200
    assert response.json() == {
        "order_id": "ord_1001",
        "amount_cents": 3998,
        "installments": 2,
        "per_installment_cents": 1999,
    }
