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
