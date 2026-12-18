from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_bug_1_optional_promo_omitted_crashes() -> None:
    response = client.post(
        "/api/orders",
        json={
            "customer_id": "cust_42",
            "items": [{"sku": "sku_widget", "quantity": 1, "unit_price_cents": 1999}],
        },
    )
    assert response.status_code == 500


def test_bug_2_multi_currency_conversion_crashes() -> None:
    response = client.get("/api/orders/ord_1001/total", params={"currency": "EUR"})
    assert response.status_code == 500


def test_bug_3_empty_inventory_array_crashes() -> None:
    response = client.post("/api/inventory/check", json={"items": []})
    assert response.status_code == 500


def test_bug_4_unknown_shipping_zone_crashes() -> None:
    response = client.get(
        "/api/shipping/quote",
        params={"subtotal_cents": 1000, "zone": "APAC"},
    )
    assert response.status_code == 500


def test_bug_5_customer_without_email_crashes() -> None:
    response = client.get("/api/customers/cust_77/contact")
    assert response.status_code == 500


def test_bug_6_zero_refund_installments_crashes() -> None:
    response = client.post(
        "/api/refunds/quote",
        json={"order_id": "ord_1001", "amount_cents": 3998, "installments": 0},
    )
    assert response.status_code == 500
