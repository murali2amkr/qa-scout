import json

from qa_scout.agent import SYSTEM_PROMPT, TOOLS
from qa_scout.llm import ScriptedLLM
from qa_scout.models import CHECK_TYPES


def test_tool_schemas_are_serialisable_and_complete():
    names = {t["name"] for t in TOOLS}
    assert names == {"observe", "plan_tests", "navigate", "click", "fill", "select", "report_bug", "finish"}
    json.dumps(TOOLS)
    report = next(t for t in TOOLS if t["name"] == "report_bug")
    assert set(report["input_schema"]["properties"]["check"]["properties"]["type"]["enum"]) == set(
        CHECK_TYPES
    )


def test_system_prompt_is_static_so_it_can_be_cached():
    # Dynamic values (URL, role, goal) go in the first user message, never the system prompt.
    assert "{" not in SYSTEM_PROMPT and "127.0.0.1" not in SYSTEM_PROMPT


def test_scripted_llm_returns_tool_calls_in_order():
    llm = ScriptedLLM([[("navigate", {"path": "/"})], "thinking out loud"])
    first = llm.respond("s", [], TOOLS)
    assert first.tool_calls[0].name == "navigate" and first.stop_reason == "tool_use"
    second = llm.respond("s", [], TOOLS)
    assert second.text == "thinking out loud" and not second.tool_calls
