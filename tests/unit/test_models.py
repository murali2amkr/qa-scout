import pytest

from qa_scout.config import Config, Credentials
from qa_scout.models import Check, Finding, Locator, Step, ValidationError


def test_locator_rejects_css_and_bad_roles():
    with pytest.raises(ValidationError):
        Locator.from_dict({"by": "css", "value": "div > .btn"})
    with pytest.raises(ValidationError):
        Locator.from_dict({"by": "role", "value": "div.btn"})
    loc = Locator.from_dict({"by": "role", "value": "button", "name": "Log in"})
    assert loc.describe() == "button 'Log in'"


def test_check_requires_fields_for_its_type():
    with pytest.raises(ValidationError, match="needs a locator"):
        Check.from_dict({"type": "text_equals", "expected": "$1"})
    with pytest.raises(ValidationError, match="needs 'path'"):
        Check.from_dict({"type": "status_ok"})
    with pytest.raises(ValidationError, match="milliseconds"):
        Check.from_dict({"type": "max_load_ms", "path": "/orders", "expected": "fast"})
    c = Check.from_dict(
        {"type": "text_equals", "locator": {"by": "testid", "value": "cart-total"}, "expected": "$72.00"}
    )
    assert "cart-total" in c.describe()


def test_finding_round_trip_and_fingerprint():
    f = Finding(
        title="Wrong total",
        severity="high",
        category="functional",
        role="customer",
        url="/cart",
        expected="$72.00",
        actual="$76.00",
        steps=[
            Step(1, "navigate", "/products", value="/products"),
            Step(2, "click", "/products", locator=Locator("role", "button", "Add to cart")),
        ],
        check=Check("text_equals", Locator("testid", "cart-total"), "$72.00"),
    )
    again = Finding.from_dict(f.to_dict())
    assert again == f
    assert again.fingerprint() == f.fingerprint()
    assert again.steps[1].describe() == "Click button 'Add to cart'"


def test_unknown_severity_and_category_are_normalised():
    f = Finding("t", "urgent!!", "weird", "customer", "/", "e", "a")
    assert (f.severity, f.category) == ("medium", "other")


def test_config_reads_role_credentials_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_USER_ADMIN", "root")
    monkeypatch.setenv("APP_PASSWORD_ADMIN", "s3cret-pw")
    monkeypatch.setenv("APP_USER", "default")
    monkeypatch.setenv("APP_PASSWORD", "default-pw")
    (tmp_path / "c.toml").write_text('roles = ["admin", "customer"]\nbase_url = "http://localhost:1/"\n')
    cfg = Config.load(tmp_path / "c.toml")
    assert cfg.credentials("admin") == Credentials("root", "s3cret-pw")
    assert cfg.credentials("customer").username == "default"  # falls back to APP_USER
    assert "s3cret-pw" not in repr(cfg.credentials("admin"))
    assert "s3cret-pw" in cfg.secrets()
    assert cfg.url("/cart") == "http://localhost:1/cart"
    assert cfg.lower_roles() == ["customer"]
