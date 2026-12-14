"""Deterministic bug detectors ("oracles") that run after every browser action.

They catch objective failures - server errors, JavaScript errors, slow pages, missing alt text -
without spending tokens and without depending on the model's judgement. The model is left to
do what only it can: decide what to try, and judge whether *values and behaviour* are right.
"""

from __future__ import annotations

from urllib.parse import urlparse

from .models import Check, Finding, Step


def scenario_steps(steps: list[Step]) -> list[Step]:
    """The successful steps since the most recent navigation: the shortest useful repro."""
    ok = [s for s in steps if s.ok]
    start = max((i for i, s in enumerate(ok) if s.action == "navigate"), default=0)
    return ok[start:]


class FindingStore:
    """Collects findings, drops duplicates and gives each one a stable id."""

    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self._seen: set[str] = set()

    def add(self, finding: Finding) -> bool:
        key = finding.fingerprint()
        if key in self._seen:
            return False
        self._seen.add(key)
        finding.id = finding.id or f"F-{len(self.findings) + 1:03d}"
        self.findings.append(finding)
        return True


def check_page(browser, slow_ms: int, a11y_checked: set[str], navigated: bool) -> list[Finding]:
    """Turn what the browser noticed since the last call into findings."""
    found: list[Finding] = []
    signals = browser.take_signals()
    url = browser.path()
    path_only = urlparse(url).path
    steps = scenario_steps(browser.steps)
    role = browser.role

    for err in signals.server_errors:
        u = urlparse(err["url"])
        p = u.path + (f"?{u.query}" if u.query else "")
        is_get_doc = err["method"] == "GET"
        found.append(
            Finding(
                title=f"Server error {err['status']} on {err['method']} {p}",
                severity="high",
                category="error",
                role=role,
                url=p,
                expected="The request succeeds or shows a friendly error message.",
                actual=f"HTTP {err['status']} from {err['method']} {p}.",
                steps=steps,
                check=Check("status_ok", path=p) if is_get_doc else None,
                source="oracle",
            )
        )

    if signals.console_errors:
        found.append(
            Finding(
                title=f"JavaScript error on {path_only}",
                severity="medium",
                category="error",
                role=role,
                url=url,
                expected="No JavaScript errors in the console.",
                actual="; ".join(signals.console_errors[:3]),
                steps=steps,
                check=Check("no_console_errors"),
                source="oracle",
            )
        )

    if navigated and browser.last_load_ms and browser.last_load_ms > slow_ms:
        found.append(
            Finding(
                title=f"Slow page: {path_only} took {browser.last_load_ms} ms",
                severity="medium",
                category="performance",
                role=role,
                url=path_only,
                expected=f"Page loads in under {slow_ms} ms.",
                actual=f"Page took {browser.last_load_ms} ms to load.",
                steps=steps,
                check=Check("max_load_ms", path=path_only, expected=str(slow_ms)),
                source="oracle",
            )
        )

    if path_only not in a11y_checked and browser.last_status and browser.last_status < 400:
        a11y_checked.add(path_only)
        issues = browser.a11y_issues()
        by_rule: dict[str, list[str]] = {}
        for issue in issues:
            by_rule.setdefault(issue["rule"], []).append(issue["html"])
        if "img-alt" in by_rule:
            n = len(by_rule["img-alt"])
            found.append(
                Finding(
                    title=f"{n} image(s) without alt text on {path_only}",
                    severity="medium",
                    category="accessibility",
                    role=role,
                    url=path_only,
                    expected="Every image has an alt attribute (WCAG 1.1.1).",
                    actual=f"{n} <img> element(s) have no alt attribute, e.g. {by_rule['img-alt'][0]}",
                    steps=[],
                    check=Check("images_have_alt", path=path_only),
                    source="oracle",
                )
            )
        for rule, label in (
            ("input-label", "form field(s) without a label"),
            ("control-name", "button(s)/link(s) without an accessible name"),
        ):
            if rule in by_rule:
                found.append(
                    Finding(
                        title=f"{len(by_rule[rule])} {label} on {path_only}",
                        severity="low",
                        category="accessibility",
                        role=role,
                        url=path_only,
                        expected="Every control has an accessible name (WCAG 4.1.2).",
                        actual=f"e.g. {by_rule[rule][0]}",
                        steps=[],
                        check=None,
                        source="oracle",
                    )
                )
    return found
