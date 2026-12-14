from qa_scout.llm import ScriptedLLM
from qa_scout.permissions import expected_access, run_permissions


def test_permissions_finds_the_authz_bug_and_smoke_bugs_without_an_llm(pw_browser, cfg, tmp_path):
    result = run_permissions(pw_browser, cfg, tmp_path, llm=None, log=lambda k, t: None)
    confirmed = {(f.check.type, f.check.path, f.role) for f in result.findings if f.status == "confirmed"}
    assert ("access_denied", "/admin/orders", "customer") in confirmed
    assert ("access_denied", "/admin/products", "customer") not in confirmed  # correctly protected
    assert ("status_ok", "/products?q=", "admin") in confirmed or (
        "status_ok",
        "/products?q=",
        "customer",
    ) in confirmed
    assert any(c[0] == "max_load_ms" for c in confirmed)
    assert any(c[0] == "images_have_alt" for c in confirmed)
    matrix = result.permissions["matrix"]
    assert matrix["/admin/products"]["customer"].startswith("denied")
    assert "should be denied" in matrix["/admin/orders"]["customer"]


def test_without_rules_claude_judges_hidden_pages(pw_browser, cfg, tmp_path):
    cfg.permission_rules = {}
    llm = ScriptedLLM([[("verdicts", {"verdicts": [{"path": "/admin/orders", "should_deny": True}]})]])
    result = run_permissions(pw_browser, cfg, tmp_path, llm=llm, log=lambda k, t: None)
    assert any("/admin/orders" in f.title and f.status == "confirmed" for f in result.findings)
    assert (
        "hidden" in llm.requests[0]["messages"][0]["content"]
        or "admin UI" in llm.requests[0]["messages"][0]["content"]
    )


def test_expected_access_rules(cfg):
    assert expected_access(cfg, "customer", "/admin/x", discoverable=False) is False
    assert expected_access(cfg, "admin", "/admin/x", discoverable=False) is True
    assert expected_access(cfg, "customer", "/cart", discoverable=True) is True
    assert expected_access(cfg, "customer", "/secret", discoverable=False) is None
