"""The exploratory-testing agent: a plain observe -> plan -> act -> check loop over browser tools.

Why a hand-written loop instead of a framework or hosted agent?
Every tool call has to pass through our own code: the safety guard, the step/time/cost budget,
the oracles that run after each action, and the replay that confirms a bug before it is
accepted. Owning the ~100-line loop makes all of that explicit and easy to test with a fake LLM.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import oracles
from .browser import Browser
from .config import Config
from .llm import LLM, LLMTurn, ToolCall
from .models import (
    CATEGORIES,
    CHECK_TYPES,
    LOCATOR_KINDS,
    SEVERITIES,
    Check,
    Finding,
    Locator,
    ValidationError,
)
from .safety import Budget, redact
from .verify import verify

SYSTEM_PROMPT = """You are qa-scout, a senior exploratory tester. You test a web application in a real \
browser, the way a skilled manual tester would, and you report only bugs you can show.

How you work:
1. Observe the page first. Read the accessibility tree and the test ids.
2. Call plan_tests with concrete test ideas for the goal: happy paths, edge cases, invalid input, \
boundary values (0, 1, -1, very large, empty, whitespace, wrong case), and things that should be \
impossible for this role.
3. Execute the ideas one at a time with navigate / click / fill / select. Observe after anything that \
changes the page. Work out the expected result yourself before checking it (e.g. compute totals by hand).
4. When something is wrong, call report_bug with the exact step numbers that reproduce it from a fresh \
login, and a machine-checkable `check` describing the CORRECT behaviour (the check must fail while the \
bug exists). qa-scout replays your steps in a new session and tells you if the bug reproduced. If it \
did not, fix your steps or check and report again, or drop it.
5. Call finish when your ideas are covered or you are told the budget is nearly used up.

Rules:
- Locators: use role + accessible name, label, or test id exactly as shown in the observation. Never CSS.
- Steps you cite must start from a fresh session: include navigation and every action that sets up \
state (e.g. adding items to the cart). Prefer navigate steps to clicking through menus.
- Automatic detectors already report server errors, JavaScript errors, slow pages and missing alt \
text. Do not report those again; focus on wrong values, broken flows, missing validation, buttons \
that do nothing and permission problems.
- Stay on the target site. Some requests (payments, emails, writes in dry-run) are blocked on purpose; \
a blocked request is not a bug.
- Be precise and brief. A false alarm costs a developer time."""

LOCATOR_SCHEMA = {
    "type": "object",
    "description": "How to find an element. by=role uses an ARIA role (button, link, textbox...) plus "
    "its accessible name; by=label uses the form label text; by=testid uses data-test.",
    "properties": {
        "by": {"type": "string", "enum": list(LOCATOR_KINDS)},
        "value": {"type": "string", "description": "role, label text, test id, text or placeholder"},
        "name": {"type": "string", "description": "accessible name (only for by=role)"},
    },
    "required": ["by", "value"],
}

CHECK_SCHEMA = {
    "type": "object",
    "description": "The CORRECT behaviour, evaluated after replaying the steps. Types: "
    + "; ".join(f"{k} (locator={v[0]}, expected={v[1]}, path={v[2]})" for k, v in CHECK_TYPES.items()),
    "properties": {
        "type": {"type": "string", "enum": list(CHECK_TYPES)},
        "locator": LOCATOR_SCHEMA,
        "expected": {"type": "string"},
        "path": {"type": "string", "description": "app path such as /admin/orders"},
    },
    "required": ["type"],
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "observe",
        "description": "Read the current page: URL, HTTP status, load time, accessibility "
        "tree and data-test ids. Set screenshot=true to also see the page (costs more tokens).",
        "input_schema": {"type": "object", "properties": {"screenshot": {"type": "boolean"}}},
    },
    {
        "name": "plan_tests",
        "description": "Record your test ideas before executing them.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ideas": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "idea": {"type": "string"},
                            "kind": {
                                "type": "string",
                                "enum": ["happy", "edge", "negative", "boundary", "permission"],
                            },
                        },
                        "required": ["idea", "kind"],
                    },
                }
            },
            "required": ["ideas"],
        },
    },
    {
        "name": "navigate",
        "description": "Open a path on the target site, e.g. /cart or /products?q=mouse.",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    {
        "name": "click",
        "description": "Click an element.",
        "input_schema": {
            "type": "object",
            "properties": {"locator": LOCATOR_SCHEMA},
            "required": ["locator"],
        },
    },
    {
        "name": "fill",
        "description": "Replace the value of a text field.",
        "input_schema": {
            "type": "object",
            "properties": {"locator": LOCATOR_SCHEMA, "value": {"type": "string"}},
            "required": ["locator", "value"],
        },
    },
    {
        "name": "select",
        "description": "Choose an option (by its visible label) in a <select>.",
        "input_schema": {
            "type": "object",
            "properties": {"locator": LOCATOR_SCHEMA, "value": {"type": "string"}},
            "required": ["locator", "value"],
        },
    },
    {
        "name": "report_bug",
        "description": "Report a bug. It is replayed in a fresh session to confirm it.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "severity": {"type": "string", "enum": list(SEVERITIES)},
                "category": {"type": "string", "enum": list(CATEGORIES)},
                "expected": {"type": "string"},
                "actual": {"type": "string"},
                "steps": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "step numbers (from tool results) that reproduce the bug, in order",
                },
                "check": CHECK_SCHEMA,
            },
            "required": ["title", "severity", "category", "expected", "actual", "steps", "check"],
        },
    },
    {
        "name": "finish",
        "description": "End the session with a short summary.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "reproduced": {
                    "type": "boolean",
                    "description": "reproduce mode only: was the reported bug reproduced?",
                },
            },
            "required": ["summary"],
        },
    },
]

ACTION_TOOLS = {"navigate", "click", "fill", "select"}


@dataclass
class RunResult:
    mode: str
    goal: str
    role: str
    target: str
    dry_run: bool = False
    findings: list[Finding] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # suspicions that replay did not confirm
    plan: list[dict] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    stop_reason: str = ""
    summary: str = ""
    reproduced: bool | None = None
    permissions: dict | None = None
    model: str = ""
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["findings"] = [f.to_dict() for f in self.findings]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> RunResult:
        d = dict(d)
        d["findings"] = [Finding.from_dict(f) for f in d.get("findings", [])]
        return cls(**d)

    def save(self, run_dir: Path) -> Path:
        path = run_dir / "results.json"
        path.write_text(json.dumps(self.to_dict(), indent=2))
        return path


class Agent:
    def __init__(
        self,
        llm: LLM,
        pw_browser,
        cfg: Config,
        run_dir: Path,
        role: str,
        dry_run: bool = False,
        log: Callable[[str], None] = print,
    ):
        self.llm = llm
        self.pw_browser = pw_browser
        self.cfg = cfg
        self.run_dir = run_dir
        self.role = role
        self.dry_run = dry_run
        self.log = log
        self.budget = Budget(cfg.max_steps, cfg.max_minutes * 60, cfg.max_cost_usd)
        self.store = oracles.FindingStore()
        self.a11y_checked: set[str] = set()
        self._rejected_keys: set[str] = set()  # automatic findings that replay disproved; don't retry
        self.browser: Browser | None = None
        self.result: RunResult | None = None

    # ------------------------------------------------------------ public
    def run(self, mode: str, goal: str, start_path: str = "/") -> RunResult:
        self.result = RunResult(
            mode=mode,
            goal=goal,
            role=self.role,
            target=self.cfg.base_url,
            dry_run=self.dry_run,
            model=self.llm.model,
        )
        self.browser = Browser(self.pw_browser, self.cfg, self.role, self.run_dir, self.dry_run).start()
        try:
            self._dispatch_action("navigate", {"path": start_path})
            self._loop(self._first_message(mode, goal, start_path))
        finally:
            self.browser.close()
        self.result.findings = self.store.findings
        self.result.usage = self.budget.summary()
        return self.result

    # ------------------------------------------------------------ loop
    def _first_message(self, mode: str, goal: str, start_path: str) -> str:
        lines = [
            f"Target: {self.cfg.base_url} (you are logged in as role '{self.role}').",
            f"You are on {start_path}. Budget: {self.cfg.max_steps} browser actions.",
        ]
        if self.dry_run:
            lines.append("DRY-RUN: only page loads reach the server; form submissions are blocked.")
        if mode == "reproduce":
            lines.append(
                f'Bug report from a user: "{goal}"\nTry to reproduce it. Vary inputs systematically '
                "(quantities, codes, order of actions). If it reproduces, report_bug with the minimal "
                "steps, then finish(reproduced=true). Otherwise finish(reproduced=false) and list what "
                "you tried."
            )
        else:
            lines.append(f"Goal (user story / area to test): {goal}")
        return "\n".join(lines)

    def _trace(self, kind: str, text: str) -> None:
        text = redact(text, self.cfg.secrets())
        self.result.trace.append({"kind": kind, "text": text[:600]})
        self.log(f"[{kind}] {text[:200]}")

    def _loop(self, first_message: str) -> None:
        messages: list[dict] = [{"role": "user", "content": first_message}]
        nudged = False
        while True:
            limit = self.budget.exceeded()
            if limit:
                self._stop(limit)
                return
            turn: LLMTurn = self.llm.respond(SYSTEM_PROMPT, messages, TOOLS)
            self.budget.add_usage(self.llm.model, turn.usage)
            if turn.text:
                self._trace("agent", turn.text)
            if turn.stop_reason == "refusal":
                self._stop("model declined to continue (refusal)")
                return
            messages.append({"role": "assistant", "content": turn.content})
            if not turn.tool_calls:
                if nudged:
                    self._stop("agent stopped without calling finish")
                    return
                nudged = True
                messages.append(
                    {"role": "user", "content": "Continue testing, or call finish if you are done."}
                )
                continue
            results, finished = [], False
            for call in turn.tool_calls:
                content, is_error = self._handle(call)
                results.append(
                    {"type": "tool_result", "tool_use_id": call.id, "content": content, "is_error": is_error}
                )
                finished = finished or call.name == "finish"
            if finished:
                return
            remaining = self.cfg.max_steps - self.budget.steps
            if remaining <= 3:
                results.append({"type": "text", "text": f"Only {remaining} browser actions left. Wrap up."})
            messages.append({"role": "user", "content": results})

    def _stop(self, reason: str) -> None:
        self.result.stop_reason = reason
        self._trace("stop", reason)

    # ------------------------------------------------------------ tools
    def _handle(self, call: ToolCall) -> tuple[Any, bool]:
        self._trace("tool", f"{call.name} {json.dumps(call.input)[:300]}")
        try:
            if call.name == "observe":
                return self._observe(bool(call.input.get("screenshot"))), False
            if call.name == "plan_tests":
                ideas = call.input.get("ideas", [])
                self.result.plan.extend(ideas)
                return f"Recorded {len(ideas)} test ideas.", False
            if call.name in ACTION_TOOLS:
                if self.budget.exceeded():
                    return "Budget exhausted; no more browser actions. Call finish.", True
                return json.dumps(self._dispatch_action(call.name, call.input)), False
            if call.name == "report_bug":
                return self._report_bug(call.input)
            if call.name == "finish":
                self.result.summary = call.input.get("summary", "")
                self.result.reproduced = call.input.get("reproduced")
                self.result.stop_reason = self.result.stop_reason or "agent finished"
                self._trace("finish", self.result.summary)
                return "Session finished.", False
            return f"Unknown tool {call.name}", True
        except ValidationError as exc:
            return f"Invalid input: {exc}", True

    def _dispatch_action(self, name: str, inp: dict) -> dict:
        b = self.browser
        self.budget.steps += 1
        if name == "navigate":
            result = b.navigate(str(inp.get("path", "/")))
        else:
            loc = Locator.from_dict(inp.get("locator"))
            value = str(inp.get("value", ""))
            result = {
                "click": lambda: b.click(loc),
                "fill": lambda: b.fill(loc, value),
                "select": lambda: b.select(loc, value),
            }[name]()
        navigated = name == "navigate" or bool(result.get("navigated"))
        new = []
        for finding in oracles.check_page(b, self.cfg.slow_page_ms, self.a11y_checked, navigated):
            if self._accept(finding):
                new.append(finding.title)
        if new:
            result["detected_automatically"] = new
        if b.signals.blocked:
            result["blocked_requests"] = b.signals.blocked[-3:]
        return result

    def _observe(self, screenshot: bool) -> Any:
        obs = self.browser.observe()
        text = json.dumps(obs, indent=1)
        if not screenshot:
            return text
        jpeg = self.browser.page.screenshot(type="jpeg", quality=60)
        self.browser.screenshot("observe")  # full-page PNG kept for the report
        return [
            {"type": "text", "text": text},
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.b64encode(jpeg).decode(),
                },
            },
        ]

    def _report_bug(self, inp: dict) -> tuple[str, bool]:
        by_n = {s.n: s for s in self.browser.steps}
        missing = [n for n in inp.get("steps", []) if n not in by_n]
        if missing:
            return f"Unknown step numbers {missing}. Use numbers from earlier tool results.", True
        finding = Finding(
            title=inp["title"],
            severity=inp["severity"],
            category=inp["category"],
            role=self.role,
            url=self.browser.path(),
            expected=inp["expected"],
            actual=inp["actual"],
            steps=[by_n[n] for n in inp["steps"]],
            check=Check.from_dict(inp["check"]),
            source="agent",
        )
        if finding.fingerprint() in {f.fingerprint() for f in self.store.findings}:
            return "Already reported.", False
        finding.screenshots.append(self.browser.screenshot(f"bug-{finding.title}"))
        accepted = self._accept(finding)
        if accepted:
            return f"Confirmed as {finding.id}: {finding.status}. A regression test will be generated.", False
        return (
            f"NOT reproduced on replay: {self.result.rejected[-1]['reason']}. Fix the steps or the check "
            "and report again, or move on."
        ), False

    def _accept(self, finding: Finding) -> bool:
        """Verify a finding by replay. Confirmed findings are stored; the rest are kept as 'rejected'."""
        key = finding.fingerprint()
        if key in {f.fingerprint() for f in self.store.findings} or key in self._rejected_keys:
            return False
        outcome = verify(self.pw_browser, self.cfg, finding, self.run_dir)
        if outcome.screenshot:
            finding.screenshots.append(outcome.screenshot)
        if outcome.reproduced:
            finding.status = "confirmed"
            self.store.add(finding)
            self._trace("finding", f"{finding.id} [{finding.severity}] {finding.title} - {outcome.detail}")
            return True
        if not finding.check:  # nothing to replay: keep it, clearly marked as unconfirmed
            finding.status = "suspected"
            self.store.add(finding)
            self._trace("finding", f"{finding.id} [suspected] {finding.title}")
            return True
        if finding.source == "oracle":
            self._rejected_keys.add(key)
        self.result.rejected.append(
            {"title": finding.title, "source": finding.source, "reason": outcome.detail}
        )
        self._trace("rejected", f"{finding.title}: {outcome.detail}")
        return False
