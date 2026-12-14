"""The real agent loop + real browser + demo shop, with a scripted (fake) LLM. No API calls."""

from qa_scout.agent import Agent
from qa_scout.llm import ScriptedLLM

LAPTOP = {"by": "role", "value": "button", "name": "Add Laptop Stand to cart"}
QTY = {"by": "label", "value": "Quantity for Laptop Stand"}
UPDATE = {"by": "role", "value": "button", "name": "Update quantity for Laptop Stand"}
CODE = {"by": "label", "value": "Discount code"}
APPLY = {"by": "role", "value": "button", "name": "Apply discount"}
TOTAL = {"by": "testid", "value": "cart-total"}


def discount_script(expected_total: str):
    # step 1 is the agent's automatic start navigation to /products
    return [
        [("observe", {})],
        [("plan_tests", {"ideas": [{"idea": "SAVE10 with quantity 2", "kind": "edge"}]})],
        [("click", {"locator": LAPTOP})],  # step 2
        [("fill", {"locator": QTY, "value": "2"}), ("click", {"locator": UPDATE})],  # steps 3, 4
        [("fill", {"locator": CODE, "value": "SAVE10"}), ("click", {"locator": APPLY})],  # steps 5, 6
        [
            (
                "report_bug",
                {
                    "title": "SAVE10 discount wrong with quantity 2",
                    "severity": "high",
                    "category": "functional",
                    "expected": "Total $54.00 (10% off $60.00)",
                    "actual": "Total $57.00",
                    "steps": [1, 2, 3, 4, 5, 6],
                    "check": {"type": "text_equals", "locator": TOTAL, "expected": expected_total},
                },
            )
        ],
        [("finish", {"summary": "done"})],
    ]


def test_agent_confirms_real_bug_and_runs_oracles(pw_browser, cfg, tmp_path):
    llm = ScriptedLLM(discount_script("$54.00"))
    result = Agent(llm, pw_browser, cfg, tmp_path, "customer").run("explore", "cart discounts", "/products")
    agent_findings = [f for f in result.findings if f.source == "agent"]
    assert len(agent_findings) == 1
    f = agent_findings[0]
    assert f.status == "confirmed" and [s.action for s in f.steps] == [
        "navigate",
        "click",
        "fill",
        "click",
        "fill",
        "click",
    ]
    # the oracle noticed the missing alt text on /products by itself
    assert any(x.category == "accessibility" for x in result.findings)
    assert result.plan and result.stop_reason == "agent finished"
    assert result.usage["llm_calls"] == 7 and result.usage["cost_usd"] > 0
    # the system prompt and tools were sent; tool results came back for every call
    last = llm.requests[-1]["messages"][-1]["content"]
    assert all(r["type"] == "tool_result" for r in last)


def test_agent_false_alarm_is_rejected_by_replay(pw_browser, cfg, tmp_path):
    # The agent claims the total should be $57.00, which is what the app shows: replay disproves it.
    result = Agent(ScriptedLLM(discount_script("$57.00")), pw_browser, cfg, tmp_path, "customer").run(
        "explore", "cart discounts", "/products"
    )
    assert not [f for f in result.findings if f.source == "agent"]
    assert result.rejected and "expected behaviour happened" in result.rejected[0]["reason"]


def test_agent_stops_at_step_budget(pw_browser, cfg, tmp_path):
    cfg.max_steps = 3
    script = [[("navigate", {"path": "/cart"})]] * 10
    result = Agent(ScriptedLLM(script), pw_browser, cfg, tmp_path, "customer").run(
        "explore", "x", "/products"
    )
    assert "step limit" in result.stop_reason
    assert result.usage["steps"] == 3


def test_invalid_locator_is_returned_to_the_model_as_error(pw_browser, cfg, tmp_path):
    llm = ScriptedLLM(
        [[("click", {"locator": {"by": "css", "value": ".btn"}})], [("finish", {"summary": "ok"})]]
    )
    Agent(llm, pw_browser, cfg, tmp_path, "customer").run("explore", "x", "/products")
    tool_result = llm.requests[1]["messages"][-1]["content"][0]
    assert tool_result["is_error"] and "locator.by" in tool_result["content"]
