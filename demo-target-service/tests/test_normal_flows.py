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
