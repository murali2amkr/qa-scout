import json

from qa_scout import auth
from qa_scout.browser import Browser
from qa_scout.models import Locator
from qa_scout.oracles import check_page


def test_login_saves_session_without_password(pw_browser, cfg):
    path = auth.login(pw_browser, cfg, "customer")
    text = open(path).read()
    assert "alice-test-pw" not in text
    assert json.loads(text)["cookies"]


def test_actions_are_recorded_as_steps(pw_browser, cfg, tmp_path):
    b = Browser(pw_browser, cfg, "customer", tmp_path).start()
    try:
        assert b.navigate("/products")["ok"]
        r = b.click(Locator("role", "button", "Add Laptop Stand to cart"))
        assert r["ok"] and r["url"] == "/cart"
        bad = b.click(Locator("role", "button", "Add to cart"))  # not unique on /cart -> missing
        assert not bad["ok"]
        assert [s.action for s in b.steps] == ["navigate", "click", "click"]
        assert b.steps[-1].ok is False
    finally:
        b.close()


def test_oracles_catch_server_error_slow_page_and_missing_alt(pw_browser, cfg, tmp_path):
    b = Browser(pw_browser, cfg, "customer", tmp_path).start()
    seen: set[str] = set()
    try:
        b.navigate("/products")
        titles = [f.title for f in check_page(b, cfg.slow_page_ms, seen, True)]
        assert any("without alt" in t for t in titles)
        b.navigate("/products?q=")
        found = check_page(b, cfg.slow_page_ms, seen, True)
        assert any(f.check and f.check.type == "status_ok" and f.check.path == "/products?q=" for f in found)
        b.navigate("/orders")
        found = check_page(b, cfg.slow_page_ms, seen, True)
        assert any(f.category == "performance" for f in found)
    finally:
        b.close()


def test_dry_run_blocks_writes(pw_browser, cfg, tmp_path):
    b = Browser(pw_browser, cfg, "customer", tmp_path, dry_run=True).start()
    try:
        b.navigate("/products")
        b.click(Locator("role", "button", "Add Laptop Stand to cart"))
        assert any("dry-run" in x for x in b.signals.blocked)
        assert "/products" in b.path()  # the POST never reached the server
    finally:
        b.close()


def test_session_expiry_triggers_relogin(pw_browser, cfg, tmp_path):
    b = Browser(pw_browser, cfg, "customer", tmp_path).start()
    try:
        b.context.clear_cookies()  # simulate the server expiring our session
        r = b.navigate("/cart")
        assert r["ok"] and r["url"] == "/cart"
        assert b.relogins == 1
    finally:
        b.close()
