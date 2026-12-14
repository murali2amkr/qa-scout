"""Confirm a finding by replaying its steps in a fresh browser session and evaluating its check.

This is what keeps false alarms down: the model can *suspect* a bug, but a finding is only
"confirmed" (and only gets a generated test) when a deterministic replay shows the expected
behaviour really does not happen. The same check is what the generated test asserts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .browser import Browser
from .config import Config
from .models import Check, Finding, Step
from .oracles import FindingStore


@dataclass
class VerifyResult:
    reproduced: bool
    detail: str
    screenshot: str | None = None


def replay_steps(browser: Browser, steps: list[Step]) -> str | None:
    """Run recorded steps. Returns an error message, or None if every step worked."""
    steps = [s for s in steps if s.ok]
    if not steps or steps[0].action != "navigate":
        start = steps[0].url if steps else "/"
        browser.navigate(start)
    for step in steps:
        if step.action == "navigate":
            result = browser.navigate(step.value or "/")
        elif step.action == "click":
            result = browser.click(step.locator)
        elif step.action == "fill":
            result = browser.fill(step.locator, step.value or "")
        elif step.action == "select":
            result = browser.select(step.locator, step.value or "")
        else:
            return f"unknown action {step.action}"
        if not result.get("ok"):
            return f"step {step.n} ({step.describe()}) failed on replay: {result.get('error')}"
    return None


def evaluate(browser: Browser, check: Check) -> tuple[bool, str]:
    """Evaluate a check on the current page. Returns (passes, what we observed)."""
    t = check.type
    if t in ("text_equals", "text_contains"):
        target = browser.resolve(check.locator)
        if target.count() != 1:
            return True, f"cannot evaluate: {target.count()} elements match {check.locator.describe()}"
        actual = " ".join(target.inner_text().split())
        ok = actual == check.expected if t == "text_equals" else (check.expected or "") in actual
        return ok, f"{check.locator.describe()} shows {actual!r}"
    if t == "visible":
        target = browser.resolve(check.locator)
        ok = target.count() > 0 and target.first.is_visible()
        return ok, f"{check.locator.describe()} is {'visible' if ok else 'not visible'}"
    if t == "not_visible":
        target = browser.resolve(check.locator)
        visible = [i for i in range(target.count()) if target.nth(i).is_visible()]
        return not visible, f"{len(visible)} visible element(s) match {check.locator.describe()}"
    if t == "status_ok":
        response = browser.context.request.get(browser.cfg.url(check.path))
        return response.status < 500, f"GET {check.path} returned HTTP {response.status}"
    if t == "access_denied":
        result = browser.navigate(check.path)
        landed = browser.path()
        denied = (result.get("status") or 0) in (401, 403, 404) or not landed.startswith(
            check.path.split("?")[0]
        )
        return (
            denied,
            f"as {browser.role}: GET {check.path} -> HTTP {result.get('status')}, landed on {landed}",
        )
    if t == "max_load_ms":
        result = browser.navigate(check.path)
        ms = result.get("load_ms") or 0
        return ms <= int(check.expected), f"{check.path} loaded in {ms} ms"
    if t == "images_have_alt":
        browser.navigate(check.path)
        missing = browser.page.locator("img:not([alt])").count()
        return missing == 0, f"{missing} image(s) without alt on {check.path}"
    if t == "no_console_errors":
        browser.page.wait_for_timeout(300)
        errors = browser.signals.console_errors
        return not errors, f"console errors: {errors[:2]}" if errors else "no console errors"
    return True, f"unknown check {t}"


def verify(pw_browser, cfg: Config, finding: Finding, run_dir: Path) -> VerifyResult:
    if not finding.check:
        return VerifyResult(False, "no machine-checkable expectation; left as 'suspected'")
    browser = Browser(pw_browser, cfg, finding.role, run_dir).start()
    try:
        error = replay_steps(browser, finding.steps)
        if error:
            return VerifyResult(False, error)
        passes, observed = evaluate(browser, finding.check)
        shot = browser.screenshot(f"verify-{finding.id or 'finding'}")
        if passes:
            return VerifyResult(False, f"expected behaviour happened on replay ({observed})", shot)
        return VerifyResult(True, f"reproduced on replay: {observed}", shot)
    finally:
        browser.close()


class Confirmer:
    """Gatekeeper for findings: replay each one; keep it only if the bug reproduces.

    Findings without a check can't be replayed; they are kept but marked 'suspected' (no test).
    Automatic findings that fail replay are remembered so they are not re-verified every page.
    """

    def __init__(self, pw_browser, cfg: Config, run_dir: Path, log: Callable[[str, str], None]):
        self.pw_browser = pw_browser
        self.cfg = cfg
        self.run_dir = run_dir
        self.log = log
        self.store = FindingStore()
        self.rejected: list[dict] = []
        self._rejected_keys: set[str] = set()

    def known(self, finding: Finding) -> bool:
        key = finding.fingerprint()
        return key in self._rejected_keys or any(f.fingerprint() == key for f in self.store.findings)

    def accept(self, finding: Finding) -> bool:
        if self.known(finding):
            return False
        outcome = verify(self.pw_browser, self.cfg, finding, self.run_dir)
        if outcome.screenshot:
            finding.screenshots.append(outcome.screenshot)
        if outcome.reproduced or not finding.check:
            finding.status = "confirmed" if outcome.reproduced else "suspected"
            self.store.add(finding)
            self.log("finding", f"{finding.id} [{finding.status}/{finding.severity}] {finding.title}")
            return True
        if finding.source != "agent":
            self._rejected_keys.add(finding.fingerprint())
        self.rejected.append({"title": finding.title, "source": finding.source, "reason": outcome.detail})
        self.log("rejected", f"{finding.title}: {outcome.detail}")
        return False
