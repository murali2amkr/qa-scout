"""Build eval/fixtures/reference_findings.json: one hand-written finding per planted bug.

These are NOT agent output. They are a fixed input for checking the test generator:
every test generated from them must fail on the buggy shop and pass on the fixed shop.
"""

import json
from pathlib import Path

from qa_scout.models import Check, Finding, Locator, Step


def role(name):
    return Locator("role", "button", name)


def nav(n, path):
    return Step(n, "navigate", path, value=path)


ADD_LAPTOP = role("Add Laptop Stand to cart")
TID = lambda v: Locator("testid", v)  # noqa: E731
LBL = lambda v: Locator("label", v)  # noqa: E731

findings = [
    Finding(
        "Checkout accepts an invalid email address",
        "medium",
        "validation",
        "customer",
        "/checkout",
        "An error 'Enter a valid email address' is shown and no order is placed.",
        "The order is placed with email 'not-an-email'.",
        steps=[
            nav(1, "/products"),
            Step(2, "click", "/products", ADD_LAPTOP),
            nav(3, "/checkout"),
            Step(4, "fill", "/checkout", LBL("Full name"), "Test User"),
            Step(5, "fill", "/checkout", LBL("Email"), "not-an-email"),
            Step(6, "fill", "/checkout", LBL("Address"), "1 Test Street"),
            Step(7, "fill", "/checkout", LBL("Postal code"), "12345"),
            Step(8, "fill", "/checkout", LBL("Card number"), "4242 4242 4242 4242"),
            Step(9, "click", "/checkout", role("Place order")),
        ],
        check=Check("visible", TID("error-email")),
    ),
    Finding(
        "SAVE10 discount is wrong when quantity is 2",
        "high",
        "functional",
        "customer",
        "/cart",
        "Total is $54.00 (10% off $60.00).",
        "Total is $57.00.",
        steps=[
            nav(1, "/products"),
            Step(2, "click", "/products", ADD_LAPTOP),
            Step(3, "fill", "/cart", LBL("Quantity for Laptop Stand"), "2"),
            Step(4, "click", "/cart", role("Update quantity for Laptop Stand")),
            Step(5, "fill", "/cart", LBL("Discount code"), "SAVE10"),
            Step(6, "click", "/cart", role("Apply discount")),
        ],
        check=Check("text_equals", TID("cart-total"), "$54.00"),
    ),
    Finding(
        "'Clear cart' button does nothing",
        "medium",
        "functional",
        "customer",
        "/cart",
        "The cart is emptied.",
        "The cart still contains the item.",
        steps=[
            nav(1, "/products"),
            Step(2, "click", "/products", ADD_LAPTOP),
            Step(3, "click", "/cart", role("Clear cart")),
        ],
        check=Check("not_visible", TID("cart-line")),
    ),
    Finding(
        "Empty product search returns HTTP 500",
        "high",
        "error",
        "customer",
        "/products?q=",
        "An empty search shows all products.",
        "HTTP 500 Internal Server Error.",
        check=Check("status_ok", path="/products?q="),
    ),
    Finding(
        "Product search is case-sensitive",
        "low",
        "functional",
        "customer",
        "/products?q=mouse",
        "Searching 'mouse' finds 'Wireless Mouse'.",
        "0 products found.",
        steps=[
            nav(1, "/products"),
            Step(2, "fill", "/products", LBL("Search products"), "mouse"),
            Step(3, "click", "/products", role("Search")),
        ],
        check=Check("text_equals", TID("result-count"), "1 product(s)"),
    ),
    Finding(
        "Product images have no alt text",
        "medium",
        "accessibility",
        "customer",
        "/products",
        "Every image has alt text.",
        "4 images have no alt attribute.",
        check=Check("images_have_alt", path="/products"),
    ),
    Finding(
        "My orders page is slow",
        "medium",
        "performance",
        "customer",
        "/orders",
        "Loads in under 2000 ms.",
        "Takes about 3000 ms.",
        check=Check("max_load_ms", path="/orders", expected="2000"),
    ),
    Finding(
        "Customer can open the admin orders page",
        "critical",
        "permissions",
        "customer",
        "/admin/orders",
        "Customers get 403 or are redirected.",
        "Customers see every order with emails and addresses.",
        check=Check("access_denied", path="/admin/orders"),
    ),
    Finding(
        "Cart accepts a negative quantity",
        "high",
        "validation",
        "customer",
        "/cart",
        "Quantity -1 is rejected; total stays $30.00.",
        "Total becomes -$30.00.",
        steps=[
            nav(1, "/products"),
            Step(2, "click", "/products", ADD_LAPTOP),
            Step(3, "fill", "/cart", LBL("Quantity for Laptop Stand"), "-1"),
            Step(4, "click", "/cart", role("Update quantity for Laptop Stand")),
        ],
        check=Check("text_equals", TID("cart-total"), "$30.00"),
    ),
]

for i, f in enumerate(findings, 1):
    f.id, f.status, f.source = f"REF-{i:03d}", "confirmed", "reference"

out = Path(__file__).parent / "fixtures" / "reference_findings.json"
out.write_text(json.dumps({"_note": __doc__.strip(), "findings": [f.to_dict() for f in findings]}, indent=2))
print(f"wrote {out}")
