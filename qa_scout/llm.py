"""The only module that talks to the Claude API.

Everything else depends on the small `LLM` protocol below, so unit tests swap in a scripted
fake and never call the network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class LLMTurn:
    content: list[Any]  # assistant content, appended to history unchanged (keeps thinking blocks valid)
    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    stop_reason: str = "end_turn"
    usage: dict[str, int] = field(default_factory=dict)


class LLM(Protocol):
    model: str

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurn: ...


class ClaudeLLM:
    """Claude via the Anthropic SDK.

    * adaptive thinking, with `effort` as the cost/quality dial
    * prompt caching on the stable prefix (system prompt + tool definitions)
    * server-side refusal fallback, so a false-positive safety decline does not end a run
    """

    def __init__(self, model: str = "claude-opus-5-5", effort: str = "medium"):
        import anthropic  # imported lazily so the package works without an API key for offline modes

        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurn:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            tools=tools,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in response.content if b.type == "tool_use"]
        text = "\n".join(b.text for b in response.content if b.type == "text")
        u = response.usage
        usage = {
            "input_tokens": u.input_tokens or 0,
            "output_tokens": u.output_tokens or 0,
            "cache_creation_input_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0,
            "cache_read_input_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
        }
        return LLMTurn(
            content=list(response.content),
            tool_calls=calls,
            text=text,
            stop_reason=response.stop_reason or "end_turn",
            usage=usage,
        )


class ScriptedLLM:
    """A fake LLM for tests and offline demos: returns pre-written turns in order.

    Each scripted turn is a list of (tool_name, input) pairs, or a plain string for a text-only turn.
    """

    def __init__(self, script: list[list[tuple[str, dict]] | str], model: str = "claude-opus-5-5"):
        self.script = list(script)
        self.model = model
        self.requests: list[dict] = []  # what the agent sent, for assertions in tests

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurn:
        self.requests.append({"system": system, "messages": [dict(m) for m in messages], "tools": tools})
        if not self.script:
            return LLMTurn(
                content=[{"type": "text", "text": "done"}],
                text="done",
                usage={"input_tokens": 100, "output_tokens": 10},
            )
        turn = self.script.pop(0)
        if isinstance(turn, str):
            return LLMTurn(
                content=[{"type": "text", "text": turn}],
                text=turn,
                usage={"input_tokens": 100, "output_tokens": 10},
            )
        n = len(self.requests)
        calls = [ToolCall(f"toolu_{n}_{i}", name, inp) for i, (name, inp) in enumerate(turn)]
        content = [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        return LLMTurn(
            content=content,
            tool_calls=calls,
            stop_reason="tool_use",
            usage={"input_tokens": 1000, "output_tokens": 100},
        )
