import pytest

from qa_scout.safety import (
    Budget,
    SafetyError,
    blocked_reason,
    check_target,
    cost_usd,
    is_allowed_url,
    looks_like_production,
    redact,
)

ALLOWED = ["127.0.0.1", "localhost", "shop.staging.example.com"]


@pytest.mark.parametrize(
    "url,ok",
    [
        ("http://127.0.0.1:5000/cart", True),
        ("http://localhost/x", True),
        ("https://api.shop.staging.example.com/v1", True),  # subdomain of an allowed domain
        ("https://evil.com/?next=127.0.0.1", False),
        ("https://shop.staging.example.com.evil.com/", False),  # suffix trick
        ("data:image/png;base64,xx", True),
        ("file:///etc/passwd", False),
        ("javascript:alert(1)", False),
    ],
)
def test_allowed_domains(url, ok):
    assert is_allowed_url(url, ALLOWED) is ok


@pytest.mark.parametrize(
    "url,prod",
    [
        ("http://127.0.0.1:5000", False),
        ("http://localhost:3000", False),
        ("http://10.0.0.5", False),
        ("https://staging.shop.com", False),
        ("https://shop-qa.internal.io", False),
        ("https://www.shop.com", True),
        ("https://8.8.8.8", True),
    ],
)
def test_production_detection(url, prod):
    assert looks_like_production(url) is prod


def test_check_target_refuses_production_without_flag():
    with pytest.raises(SafetyError, match="production"):
        check_target("https://www.shop.com", ["shop.com"])
    check_target("https://www.shop.com", ["shop.com"], allow_production=True)


def test_check_target_refuses_unlisted_domain():
    with pytest.raises(SafetyError, match="allowed_domains"):
        check_target("http://other.test", ALLOWED)


def test_blocked_requests():
    pats = ["*/api/send-*", "*stripe.com*"]
    base = "http://127.0.0.1:5000"
    assert blocked_reason(base + "/cart", "GET", ALLOWED, pats, dry_run=False) is None
    assert blocked_reason(base + "/cart/add", "POST", ALLOWED, pats, dry_run=False) is None
    assert "dry-run" in blocked_reason(base + "/cart/add", "POST", ALLOWED, pats, dry_run=True)
    assert "blocked pattern" in blocked_reason(base + "/api/send-receipt", "POST", ALLOWED, pats, False)
    assert "off-site" in blocked_reason("https://js.stripe.com/v3", "GET", ALLOWED, pats, False)


def test_budget_limits():
    b = Budget(max_steps=2, max_seconds=100, max_cost_usd=1.0)
    assert b.exceeded() is None
    b.steps = 2
    assert "step limit" in b.exceeded()
    b = Budget(max_steps=10, max_seconds=100, max_cost_usd=0.01)
    b.add_usage("claude-opus-5-5", {"input_tokens": 10_000, "output_tokens": 1_000})
    assert b.cost == pytest.approx(0.06)
    assert "cost limit" in b.exceeded()


def test_cost_includes_cache_tokens():
    assert cost_usd("claude-opus-5-5", 0, 0, cache_write=1_000_000, cache_read=1_000_000) == pytest.approx(
        5.2
    )


def test_redact():
    assert redact("password is hunter22 ok", ["hunter22"]) == "password is *** ok"
    assert redact("abc", ["a"]) == "abc"  # too-short secrets are ignored to avoid mangling text
