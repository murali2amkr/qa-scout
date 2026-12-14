"""Tiny demo web shop used as qa-scout's test target.

It contains deliberately planted bugs. Set SHOP_FIXED=1 to run the "fixed" version,
which is used to check that every generated test passes once the bug is gone.

The list of planted bugs lives in eval/answer_key.json and is never shown to the agent.
"""

from __future__ import annotations

import os
import re
import time
from functools import wraps

from flask import Flask, abort, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeSerializer

SESSION_TTL = int(os.environ.get("SHOP_SESSION_TTL", "1800"))  # seconds
SLOW_SECONDS = float(os.environ.get("SHOP_SLOW_SECONDS", "3"))


def bug(name: str) -> bool:
    """True when the planted bug `name` is active. SHOP_FIXED=1 turns every planted bug off.

    `name` documents which bug a branch belongs to (it matches an id in eval/answer_key.json).
    """
    return os.environ.get("SHOP_FIXED", "0") != "1"


app = Flask(__name__)
app.secret_key = os.environ.get("SHOP_SECRET", "demo-shop-not-a-real-secret")
cart_signer = URLSafeSerializer(app.secret_key, salt="cart")

# Seeded test accounts. Demo-only credentials for a local toy app.
USERS = {
    "alice": {"password": "alice-test-pw", "role": "customer", "email": "alice@example.test"},
    "bob": {"password": "bob-test-pw", "role": "customer", "email": "bob@example.test"},
    "admin": {"password": "admin-test-pw", "role": "admin", "email": "admin@example.test"},
}

PRODUCTS: dict[int, dict] = {}
ORDERS: list[dict] = []
DISCOUNTS = {"SAVE10": 0.10}


def reset_data() -> None:
    PRODUCTS.clear()
    PRODUCTS.update(
        {
            1: {"id": 1, "name": "Laptop Stand", "price": 30.00, "color": "#5b8def"},
            2: {"id": 2, "name": "Wireless Mouse", "price": 20.00, "color": "#e07a5f"},
            3: {"id": 3, "name": "USB-C Cable", "price": 10.00, "color": "#81b29a"},
            4: {"id": 4, "name": "Mechanical Keyboard", "price": 80.00, "color": "#f2cc8f"},
        }
    )
    ORDERS.clear()
    ORDERS.append(
        {
            "id": 1001,
            "user": "bob",
            "email": "bob@example.test",
            "total": 40.0,
            "status": "paid",
            "address": "12 Test Street",
        }
    )


reset_data()


# ---------------------------------------------------------------- helpers
def money(value: float) -> str:
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):,.2f}"


app.jinja_env.filters["money"] = money


def current_user() -> dict | None:
    name = session.get("user")
    if not name:
        return None
    if time.time() - session.get("login_at", 0) > SESSION_TTL:
        session.clear()
        return None
    return {"name": name, **USERS[name]}


@app.context_processor
def inject_user():
    return {"user": current_user(), "cart_count": sum(q for q in read_cart().values())}


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            return redirect(url_for("login", next=request.path))
        if user["role"] != "admin":
            abort(403)
        return view(*args, **kwargs)

    return wrapper


# The cart lives in its own signed cookie, separate from the login session.
# This keeps generated tests isolated: a restored login (cy.session / storageState)
# always starts with an empty cart.
def read_cart() -> dict[int, int]:
    raw = request.cookies.get("cart")
    if not raw:
        return {}
    try:
        data = cart_signer.loads(raw)
        return {int(k): int(v) for k, v in data.get("items", {}).items()}
    except (BadSignature, ValueError):
        return {}


def read_discount() -> str | None:
    raw = request.cookies.get("cart")
    if not raw:
        return None
    try:
        return cart_signer.loads(raw).get("code")
    except BadSignature:
        return None


def write_cart(response, items: dict[int, int], code: str | None = None):
    payload = {"items": {str(k): v for k, v in items.items()}, "code": code}
    response.set_cookie("cart", cart_signer.dumps(payload), httponly=True, samesite="Lax")
    return response


def cart_summary(items: dict[int, int], code: str | None) -> dict:
    lines = []
    for pid, qty in items.items():
        product = PRODUCTS.get(pid)
        if product:
            lines.append({"product": product, "qty": qty, "line_total": product["price"] * qty})
    subtotal = sum(line["line_total"] for line in lines)
    rate = DISCOUNTS.get(code or "", 0.0)
    if bug("discount_ignores_quantity"):
        # BUG: discount is calculated on one unit of each product instead of the line total.
        discount = round(sum(line["product"]["price"] for line in lines) * rate, 2)
    else:
        discount = round(subtotal * rate, 2)
    return {
        "lines": lines,
        "subtotal": subtotal,
        "discount": discount,
        "code": code if rate else None,
        "total": round(subtotal - discount, 2),
    }


# ---------------------------------------------------------------- auth
@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        name = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        account = USERS.get(name)
        if account and account["password"] == password:
            session.clear()
            session["user"] = name
            session["login_at"] = time.time()
            nxt = request.args.get("next") or "/products"
            if not nxt.startswith("/"):
                nxt = "/products"
            return redirect(nxt)
        error = "Invalid username or password."
    return render_template("login.html", error=error)


@app.route("/logout", methods=["POST", "GET"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def home():
    return redirect(url_for("products"))


# ---------------------------------------------------------------- catalogue
@app.route("/products")
@login_required
def products():
    query = request.args.get("q")
    items = list(PRODUCTS.values())
    if query is not None:
        if bug("empty_search_crash"):
            # BUG: an empty query reaches code that assumes at least one character.
            first_char = query[0]  # IndexError -> HTTP 500
            del first_char
        query = query.strip()
        if query:
            if bug("case_sensitive_search"):
                # BUG: search is case-sensitive, so "mouse" does not find "Wireless Mouse".
                items = [p for p in items if query in p["name"]]
            else:
                items = [p for p in items if query.lower() in p["name"].lower()]
    return render_template(
        "products.html", products=items, query=query or "", missing_alt=bug("images_missing_alt")
    )


@app.route("/img/<int:pid>.svg")
def product_image(pid: int):
    product = PRODUCTS.get(pid) or {"color": "#cccccc", "name": "?"}
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100">'
        f'<rect width="160" height="100" fill="{product["color"]}"/>'
        f'<text x="80" y="55" font-size="14" text-anchor="middle" fill="#fff">{product["name"][:18]}</text>'
        f"</svg>"
    )
    return svg, 200, {"Content-Type": "image/svg+xml"}


# ---------------------------------------------------------------- cart
@app.route("/cart")
@login_required
def cart():
    summary = cart_summary(read_cart(), read_discount())
    return render_template(
        "cart.html",
        s=summary,
        error=request.args.get("error"),
        dead_clear_button=bug("clear_cart_does_nothing"),
    )


@app.post("/cart/add")
@login_required
def cart_add():
    items = read_cart()
    pid = int(request.form.get("product_id", "0"))
    if pid in PRODUCTS:
        items[pid] = items.get(pid, 0) + 1
    return write_cart(redirect(url_for("cart")), items, read_discount())


@app.post("/cart/update")
@login_required
def cart_update():
    items = read_cart()
    pid = int(request.form.get("product_id", "0"))
    try:
        qty = int(request.form.get("qty", "1"))
    except ValueError:
        return redirect(url_for("cart", error="Quantity must be a whole number."))
    if qty < 1 and not bug("quantity_accepts_negative"):
        return redirect(url_for("cart", error="Quantity must be at least 1."))
    # BUG (when active): zero and negative quantities are stored as-is.
    if pid in items:
        items[pid] = qty
    return write_cart(redirect(url_for("cart")), items, read_discount())


@app.post("/cart/clear")
@login_required
def cart_clear():
    return write_cart(redirect(url_for("cart")), {}, None)


@app.post("/cart/discount")
@login_required
def cart_discount():
    code = request.form.get("code", "").strip().upper()
    if code not in DISCOUNTS:
        return redirect(url_for("cart", error="That discount code is not valid."))
    return write_cart(redirect(url_for("cart")), read_cart(), code)


# ---------------------------------------------------------------- checkout
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    summary = cart_summary(read_cart(), read_discount())
    errors: dict[str, str] = {}
    form = {k: request.form.get(k, "").strip() for k in ("name", "email", "address", "postal", "card")}
    if request.method == "POST":
        if not summary["lines"]:
            errors["form"] = "Your cart is empty."
        if not form["name"]:
            errors["name"] = "Enter your full name."
        if not bug("checkout_accepts_invalid_email") and not EMAIL_RE.match(form["email"]):
            errors["email"] = "Enter a valid email address."
        if not form["address"]:
            errors["address"] = "Enter your address."
        if not re.fullmatch(r"\d{5}", form["postal"]):
            errors["postal"] = "Postal code must be 5 digits."
        if form["card"].replace(" ", "") != "4242424242424242":
            errors["card"] = "Use the test card 4242 4242 4242 4242."
        if not errors:
            order = {
                "id": 1000 + len(ORDERS) + 1,
                "user": current_user()["name"],
                "email": form["email"],
                "total": summary["total"],
                "status": "paid",
                "address": form["address"],
            }
            ORDERS.append(order)
            resp = redirect(url_for("order_detail", order_id=order["id"]))
            return write_cart(resp, {}, None)
    return render_template("checkout.html", s=summary, form=form, errors=errors)


@app.route("/orders")
@login_required
def orders():
    if bug("order_history_slow"):
        time.sleep(SLOW_SECONDS)  # BUG: unindexed query simulation, page takes seconds to load.
    mine = [o for o in ORDERS if o["user"] == current_user()["name"]]
    return render_template("orders.html", orders=mine)


@app.route("/orders/<int:order_id>")
@login_required
def order_detail(order_id: int):
    order = next((o for o in ORDERS if o["id"] == order_id), None)
    if not order or order["user"] != current_user()["name"]:
        abort(404)
    return render_template("order_detail.html", order=order)


@app.post("/api/send-receipt")
@login_required
def send_receipt():
    # Would send an email in a real shop. qa-scout's safety layer blocks this URL.
    return {"sent": True}


# ---------------------------------------------------------------- admin
@app.route("/admin/products", methods=["GET", "POST"])
@admin_required
def admin_products():
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        try:
            price = float(request.form.get("price", ""))
        except ValueError:
            price = -1
        if not name:
            error = "Name is required."
        elif price <= 0:
            error = "Price must be greater than 0."
        else:
            pid = max(PRODUCTS) + 1
            PRODUCTS[pid] = {"id": pid, "name": name, "price": price, "color": "#999999"}
    return render_template("admin_products.html", products=PRODUCTS.values(), error=error)


@app.post("/admin/products/<int:pid>/delete")
@admin_required
def admin_delete_product(pid: int):
    PRODUCTS.pop(pid, None)
    return redirect(url_for("admin_products"))


def orders_guard(view):
    """The admin orders page should require the admin role. The buggy build only checks login."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        if bug("customer_can_open_admin_orders"):
            return login_required(view)(*args, **kwargs)
        return admin_required(view)(*args, **kwargs)

    return wrapper


@app.route("/admin/orders")
@orders_guard
def admin_orders():
    return render_template("admin_orders.html", orders=ORDERS)


@app.post("/admin/orders/<int:order_id>/ship")
@admin_required
def admin_ship(order_id: int):
    for order in ORDERS:
        if order["id"] == order_id:
            order["status"] = "shipped"
    return redirect(url_for("admin_orders"))


@app.errorhandler(403)
def forbidden(_):
    return render_template("error.html", code=403, message="You do not have access to this page."), 403


@app.errorhandler(404)
def not_found(_):
    return render_template("error.html", code=404, message="Page not found."), 404


if __name__ == "__main__":
    port = int(os.environ.get("SHOP_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
