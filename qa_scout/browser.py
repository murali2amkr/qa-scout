"""A thin, safe wrapper around one Playwright page, logged in as one role.

The agent sees the app through `observe()` (accessibility tree + test ids + optional screenshot)
and changes it through `navigate / click / fill / select`, which only accept structured locators.
Every action is recorded as a Step. Deterministic "oracles" (console errors, 5xx responses, slow
pages, missing alt text) watch the page the whole time, so objective failures never depend on the
model noticing them.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PWError
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PWTimeout

from . import auth
from .config import Config
from .models import Locator, Step
from .safety import blocked_reason, redact

A11Y_JS = """() => {
  const issues = [];
  const snip = el => el.outerHTML.slice(0, 140);
  document.querySelectorAll('img').forEach(i => {
    if (!i.hasAttribute('alt')) issues.push({rule: 'img-alt', html: snip(i)});
  });
  document.querySelectorAll('input:not([type=hidden]), select, textarea').forEach(el => {
    const byFor = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    const named = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby');
    if (!(byFor || el.closest('label') || named))
      issues.push({rule: 'input-label', html: snip(el)});
  });
  document.querySelectorAll('button, a[href]').forEach(el => {
    if (!(el.innerText.trim() || el.getAttribute('aria-label') || el.getAttribute('title')))
      issues.push({rule: 'control-name', html: snip(el)});
  });
  return issues;
}"""

TESTIDS_JS = """(attr) => Array.from(document.querySelectorAll(`[${attr}]`)).slice(0, 60).map(el => ({
  testid: el.getAttribute(attr), text: (el.innerText || el.value || '').trim().slice(0, 60)
}))"""

NAV_TIMING_JS = """() => { const e = performance.getEntriesByType('navigation')[0];
  return e ? Math.round(e.responseEnd - e.startTime) : null; }"""


@dataclass
class PageSignals:
    """Things the oracles noticed since the last observe()."""

    console_errors: list[str] = field(default_factory=list)
    server_errors: list[dict] = field(default_factory=list)  # {url, status, method}
    blocked: list[str] = field(default_factory=list)


_SHOT_COUNTER = itertools.count(1)  # global, so parallel/replay sessions never overwrite screenshots


class SessionExpired(RuntimeError):
    pass


class Browser:
    TEST_ID_ATTR = "data-test"

    def __init__(self, pw_browser, cfg: Config, role: str, run_dir: Path, dry_run: bool = False):
        self.pw_browser = pw_browser
        self.cfg = cfg
        self.role = role
        self.run_dir = run_dir
        self.dry_run = dry_run
        self.steps: list[Step] = []
        self.signals = PageSignals()
        self.last_status: int | None = None
        self.last_load_ms: int | None = None
        self.relogins = 0
        self.context = None
        self.page: Page | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> Browser:
        state = auth.ensure(self.pw_browser, self.cfg, self.role)
        self._open_context(state)
        return self

    def _open_context(self, storage_state: str) -> None:
        if self.context:
            self.context.close()
        self.context = self.pw_browser.new_context(
            storage_state=storage_state, viewport={"width": 1280, "height": 800}
        )
        self.context.route("**/*", self._guard)
        self.page = self.context.new_page()
        self.page.set_default_timeout(8000)
        self.page.on("console", self._on_console)
        self.page.on("pageerror", lambda e: self.signals.console_errors.append(f"Uncaught: {str(e)[:300]}"))
        self.page.on("response", self._on_response)

    def close(self) -> None:
        if self.context:
            self.context.close()
            self.context = None

    def _guard(self, route) -> None:
        req = route.request
        reason = blocked_reason(
            req.url, req.method, self.cfg.allowed_domains, self.cfg.blocked_url_patterns, self.dry_run
        )
        if reason:
            self.signals.blocked.append(f"{req.method} {req.url}: {reason}")
            route.abort("blockedbyclient")
        else:
            route.continue_()

    def _on_console(self, msg) -> None:
        # "Failed to load resource" is the browser echoing an HTTP error status; those are already
        # reported (with better detail) by the response listener, so don't count them twice.
        if msg.type == "error" and not msg.text.startswith("Failed to load resource"):
            self.signals.console_errors.append(msg.text[:300])

    def _on_response(self, response) -> None:
        req = response.request
        if req.resource_type == "document" and req.frame == self.page.main_frame:
            self.last_status = response.status
        if response.status >= 500:
            self.signals.server_errors.append(
                {"url": response.url, "status": response.status, "method": req.method}
            )

    # ------------------------------------------------------------ helpers
    def path(self) -> str:
        u = urlparse(self.page.url)
        return u.path + (f"?{u.query}" if u.query else "")

    def resolve(self, loc: Locator):
        p = self.page
        if loc.by == "role":
            return (
                p.get_by_role(loc.value, name=loc.name, exact=True) if loc.name else p.get_by_role(loc.value)
            )
        if loc.by == "label":
            return p.get_by_label(loc.value, exact=True)
        if loc.by == "testid":
            return p.locator(f"[{self.TEST_ID_ATTR}={loc.value!r}]".replace("'", '"'))
        if loc.by == "placeholder":
            return p.get_by_placeholder(loc.value, exact=True)
        return p.get_by_text(loc.value, exact=True)

    def _record(
        self, action: str, locator: Locator | None, value: str | None, ok: bool, note: str = ""
    ) -> Step:
        safe_value = redact(value, self.cfg.secrets()) if value else value
        step = Step(
            n=len(self.steps) + 1,
            action=action,
            url=self.path(),
            locator=locator,
            value=safe_value,
            ok=ok,
            note=note,
        )
        self.steps.append(step)
        return step

    def _settle(self) -> None:
        try:
            self.page.wait_for_load_state("load", timeout=10_000)
        except PWTimeout:
            pass
        self.last_load_ms = self.page.evaluate(NAV_TIMING_JS)

    def _check_session(self, intended_path: str | None = None) -> bool:
        """If the app bounced us to the login page, the session expired: log in again.
        Returns True if a re-login happened (the caller should retry the action)."""
        if not auth.is_login_url(self.cfg, self.page.url):
            return False
        if intended_path and auth.is_login_url(self.cfg, self.cfg.url(intended_path)):
            return False  # we meant to open the login page
        if self.relogins >= 3:
            raise SessionExpired("Session keeps expiring; giving up after 3 re-logins.")
        self.relogins += 1
        state = auth.login(self.pw_browser, self.cfg, self.role)
        self._open_context(state)
        return True

    # ------------------------------------------------------------ actions
    def navigate(self, path: str) -> dict:
        url = self.cfg.url(path)
        reason = blocked_reason(url, "GET", self.cfg.allowed_domains, self.cfg.blocked_url_patterns, False)
        if reason:
            self._record("navigate", None, path, ok=False, note=reason)
            return {"ok": False, "error": f"Blocked: {reason}"}
        for _attempt in range(2):
            started = time.monotonic()
            try:
                self.page.goto(url, wait_until="load")
            except PWError as exc:
                self._record("navigate", None, path, ok=False, note=str(exc)[:200])
                return {"ok": False, "error": str(exc)[:300]}
            wall_ms = int((time.monotonic() - started) * 1000)
            self._settle()
            if not self._check_session(path):
                break
        self.last_load_ms = max(self.last_load_ms or 0, wall_ms)
        step = self._record("navigate", None, path, ok=True)
        return {
            "ok": True,
            "step": step.n,
            "status": self.last_status,
            "load_ms": self.last_load_ms,
            "url": self.path(),
        }

    def _act(self, action: str, loc: Locator, value: str | None = None) -> dict:
        before = self.page.url
        for attempt in range(2):
            try:
                target = self.resolve(loc)
                count = target.count()
                if count == 0:
                    raise LookupError(f"No element matches {loc.describe()}.")
                if count > 1:
                    raise LookupError(
                        f"{count} elements match {loc.describe()}; use a more specific locator."
                    )
                if action == "click":
                    target.click()
                elif action == "fill":
                    target.fill(value or "")
                elif action == "select":
                    target.select_option(label=value)
                self._settle()
            except (LookupError, PWError) as exc:
                if attempt == 0 and self._check_session():
                    continue
                self._record(action, loc, value, ok=False, note=str(exc).splitlines()[0][:200])
                return {"ok": False, "error": str(exc).splitlines()[0][:300]}
            if attempt == 0 and self._check_session():
                # The click itself bounced us to login. Re-login and replay from where we were.
                self.page.goto(before)
                continue
            break
        step = self._record(action, loc, value, ok=True)
        navigated = self.page.url != before
        return {
            "ok": True,
            "step": step.n,
            "url": self.path(),
            "navigated": navigated,
            "status": self.last_status if navigated else None,
        }

    def click(self, loc: Locator) -> dict:
        return self._act("click", loc)

    def fill(self, loc: Locator, value: str) -> dict:
        return self._act("fill", loc, value)

    def select(self, loc: Locator, value: str) -> dict:
        return self._act("select", loc, value)

    # ------------------------------------------------------------ observation
    def screenshot(self, label: str = "page") -> str:
        shots = self.run_dir / "screenshots"
        shots.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() else "-" for c in label)[:40]
        path = shots / f"{next(_SHOT_COUNTER):03d}-{self.role}-{safe}.png"
        self.page.screenshot(path=str(path), full_page=True)
        return str(path.relative_to(self.run_dir))

    def a11y_issues(self) -> list[dict]:
        return self.page.evaluate(A11Y_JS)

    def test_ids(self) -> list[dict]:
        return self.page.evaluate(TESTIDS_JS, self.TEST_ID_ATTR)

    def aria_snapshot(self, limit: int = 7000) -> str:
        snap = self.page.locator("body").aria_snapshot()
        snap = redact(snap, self.cfg.secrets())
        return snap if len(snap) <= limit else snap[:limit] + "\n... (truncated)"

    def take_signals(self) -> PageSignals:
        out, self.signals = self.signals, PageSignals()
        return out

    def observe(self) -> dict:
        return {
            "url": self.path(),
            "title": self.page.title(),
            "status": self.last_status,
            "load_ms": self.last_load_ms,
            "accessibility_tree": self.aria_snapshot(),
            "test_ids": self.test_ids(),
        }
