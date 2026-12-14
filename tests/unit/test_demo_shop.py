"""The demo shop's planted bugs exist in the buggy build and are gone in the fixed build."""

import pytest

from demo_shop.app import app, reset_data


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SHOP_SLOW_SECONDS", "0")
    reset_data()
    with app.test_client() as c:
        yield c


def login(c, user="alice", pw="alice-test-pw"):
    return c.post("/login", data={"username": user, "password": pw})


@pytest.mark.parametrize("fixed,expected", [("0", 500), ("1", 200)])
def test_empty_search(client, monkeypatch, fixed, expected):
    monkeypatch.setenv("SHOP_FIXED", fixed)
    login(client)
    assert client.get("/products?q=").status_code == expected


@pytest.mark.parametrize("fixed,expected", [("0", 200), ("1", 403)])
def test_admin_orders_as_customer(client, monkeypatch, fixed, expected):
    monkeypatch.setenv("SHOP_FIXED", fixed)
    login(client)
    assert client.get("/admin/orders").status_code == expected


def test_admin_products_is_protected_in_both_builds(client):
    login(client)
    assert client.get("/admin/products").status_code == 403


@pytest.mark.parametrize("fixed,expected", [("0", "$76.00"), ("1", "$72.00")])
def test_discount_with_quantity(client, monkeypatch, fixed, expected):
    monkeypatch.setenv("SHOP_FIXED", fixed)
    login(client)
    client.post("/cart/add", data={"product_id": 1})  # Laptop Stand $30
    client.post("/cart/update", data={"product_id": 1, "qty": 2})
    client.post("/cart/add", data={"product_id": 3})  # USB-C cable $10
    client.post("/cart/add", data={"product_id": 3})  # subtotal 60 + 20 = 80, 10% = 8
    client.post("/cart/discount", data={"code": "SAVE10"})
    html = client.get("/cart").get_data(as_text=True)
    assert f'data-test="cart-total">{expected}<' in html


def test_unauthenticated_redirects_to_login(client):
    r = client.get("/cart")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
