"""Permissions mode: compare what each role can see.

1. Crawl the app as the most privileged role (admin) and as every lower role.
2. Open every page admin found as each lower role, in that role's own session.
3. Decide whether each lower role *should* reach the page:
     - a rule in qa-scout.toml ([permissions.expect]) wins, e.g. "/admin/*" = ["admin"];
     - a page the role can find by itself (via its own links) is expected to be reachable;
     - a hidden page (only reachable by typing the URL) is suspicious: Claude judges it if an
       API key is set, otherwise it is reported as 'suspected' for a human to review.
4. Every violation becomes an `access_denied` finding, confirmed by replay like any other.

The crawl also runs the deterministic oracles on every page, and submits GET forms (like search)
with empty values: a cheap smoke test that needs no model at all.
"""

from __future__ import annotations

import fnmatch
import json
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

from . import oracles
from .agent import RunResult
from .browser import Browser
from .config import Config
from .llm import LLM
from .models import Check, Finding
from .safety import cost_usd
from .verify import Confirmer

LINKS_JS = """() => ({
  links: Array.from(document.querySelectorAll('a[href]')).map(a => ({href: a.getAttribute('href'),
          text: a.innerText.trim().slice(0, 60)})),
  forms: Array.from(document.querySelectorAll('form')).map(f => ({
    method: (f.getAttribute('method') || 'get').toLowerCase(), action: f.getAttribute('action') || '',
    fields: Array.from(f.querySelectorAll('input[name], select[name], textarea[name]'))
              .filter(i => i.type !== 'hidden').map(i => i.name),
    buttons: Array.from(f.querySelectorAll('button, input[type=submit]'))
              .map(b => (b.getAttribute('aria-label') || b.innerText || b.value || '').trim()).filter(Boolean)
  })),
  h1: (document.querySelector('h1') || {}).innerText || ''
})"""

SKIP_WORDS = ("logout", "log-out", "signout", "sign-out")


def _norm(base: str, href: str, current: str) -> str | None:
    url = urljoin(current, href)
    u, b = urlparse(url), urlparse(base)
    if (u.scheme, u.netloc) != (b.scheme, b.netloc):
        return None
    if any(w in u.path.lower() for w in SKIP_WORDS):
        return None
    return u.path + (f"?{u.query}" if u.query else "")


def crawl(
    browser: Browser, cfg: Config, on_page: Callable[[Browser, bool], None], max_pages: int = 40
) -> dict:
    """Breadth-first crawl of same-site links. Returns {path: page info}."""
    pages: dict[str, dict] = {}
    queue = ["/"]
    while queue and len(pages) < max_pages:
        path = queue.pop(0)
        if path in pages or urlparse(path).path == cfg.login_path:
            continue
        result = browser.navigate(path)
        landed = browser.path()
        info = {"status": result.get("status"), "landed": landed, "title": "", "h1": "", "actions": []}
        pages[path] = info
        on_page(browser, True)
        if not result.get("ok") or landed != path and landed in pages:
            continue
        if landed != path:
            pages.setdefault(landed, dict(info))
        data = browser.page.evaluate(LINKS_JS)
        info["title"], info["h1"] = browser.page.title(), data["h1"].strip()
        for link in data["links"]:
            target = _norm(cfg.base_url, link["href"], browser.page.url)
            if target and target not in pages:
                queue.append(target)
        for form in data["forms"]:
            action = _norm(cfg.base_url, form["action"] or landed, browser.page.url) or landed
            info["actions"].append(
                {"method": form["method"].upper(), "path": action, "buttons": form["buttons"]}
            )
            if form["method"] == "get" and form["fields"]:
                # Smoke probe: submit GET forms (e.g. search) with every field empty.
                probe = urlparse(action).path + "?" + urlencode({f: "" for f in form["fields"]})
                if probe not in pages:
                    queue.append(probe)
    return pages


def expected_access(cfg: Config, role: str, path: str, discoverable: bool) -> bool | None:
    """True/False if we know whether `role` should open `path`; None if it needs judgement."""
    for pattern, allowed in cfg.permission_rules.items():
        if fnmatch.fnmatch(urlparse(path).path, pattern):
            return role in allowed
    return True if discoverable else None


def judge_hidden_pages(llm: LLM, role: str, items: list[dict]) -> tuple[dict[str, bool], dict]:
    """Ask Claude which hidden-but-reachable pages `role` should NOT see.

    Returns ({path: should_deny}, usage)."""
    tool = {
        "name": "verdicts",
        "description": "Your verdict for every page.",
        "input_schema": {
            "type": "object",
            "properties": {
                "verdicts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "should_deny": {"type": "boolean"},
                            "reason": {"type": "string"},
                        },
                        "required": ["path", "should_deny"],
                    },
                }
            },
            "required": ["verdicts"],
        },
    }
    prompt = (
        f"These pages are linked only from the admin UI, but a user with role '{role}' can open them by "
        f"typing the URL:\n{json.dumps(items, indent=1)}\nFor each page decide whether a '{role}' "
        "should be denied access. Call the verdicts tool."
    )
    turn = llm.respond(
        "You are a security-minded QA engineer reviewing role-based access.",
        [{"role": "user", "content": prompt}],
        [tool],
    )
    verdicts: dict[str, bool] = {}
    for call in turn.tool_calls:
        for v in call.input.get("verdicts", []):
            verdicts[v["path"]] = bool(v["should_deny"])
    return verdicts, turn.usage


def run_permissions(
    pw_browser,
    cfg: Config,
    run_dir: Path,
    llm: LLM | None = None,
    log: Callable[[str, str], None] = lambda k, t: print(f"[{k}] {t}"),
) -> RunResult:
    result = RunResult(
        mode="permissions",
        goal="Compare what each role can see",
        role=", ".join(cfg.roles),
        target=cfg.base_url,
        model=llm.model if llm else "none (rules + heuristics only)",
    )

    def trace(kind: str, text: str) -> None:
        result.trace.append({"kind": kind, "text": text[:600]})
        log(kind, text)

    started = time.monotonic()
    confirmer = Confirmer(pw_browser, cfg, run_dir, trace)
    a11y_checked: set[str] = set()

    def on_page(browser: Browser, navigated: bool) -> None:
        for finding in oracles.check_page(browser, cfg.slow_page_ms, a11y_checked, navigated):
            confirmer.accept(finding)

    top, lower = cfg.roles[0], cfg.lower_roles()
    crawls: dict[str, dict] = {}
    for role in cfg.roles:
        browser = Browser(pw_browser, cfg, role, run_dir, dry_run=True).start()  # crawling never writes
        try:
            crawls[role] = crawl(browser, cfg, on_page)
        finally:
            browser.close()
        trace("crawl", f"{role}: found {len(crawls[role])} pages")

    matrix: dict[str, dict[str, str]] = {p: {top: str(i["status"])} for p, i in crawls[top].items()}
    usage = {"input_tokens": 0, "output_tokens": 0}
    for role in lower:
        browser = Browser(pw_browser, cfg, role, run_dir, dry_run=True).start()
        hidden: list[dict] = []
        candidates: list[tuple[str, dict]] = []
        try:
            for path, admin_info in crawls[top].items():
                if (admin_info["status"] or 500) >= 400:
                    continue
                r = browser.navigate(path)
                landed = browser.path()
                # Reachable = same page as admin lands on (e.g. "/" redirects to /products for everyone).
                admin_landed = urlparse(admin_info["landed"]).path
                reachable = (r.get("status") or 500) < 400 and urlparse(landed).path == admin_landed
                matrix[path][role] = str(r.get("status")) if reachable else f"denied ({r.get('status')})"
                if not reachable:
                    continue
                expected = expected_access(cfg, role, path, discoverable=path in crawls[role])
                if expected is False:
                    candidates.append((path, admin_info))
                elif expected is None:
                    hidden.append({"path": path, "title": admin_info["title"], "heading": admin_info["h1"]})
        finally:
            browser.close()

        verdicts: dict[str, bool] = {}
        if hidden and llm:
            verdicts, used = judge_hidden_pages(llm, role, hidden)
            for k in usage:
                usage[k] += used.get(k, 0)
            trace("judge", f"Claude reviewed {len(hidden)} hidden page(s) for {role}: {verdicts}")
        for item in hidden:
            if verdicts.get(item["path"]):
                candidates.append((item["path"], crawls[top][item["path"]]))
            elif item["path"] not in verdicts:
                confirmer.accept(
                    Finding(
                        title=f"'{role}' can open hidden page {item['path']} - review",
                        severity="low",
                        category="permissions",
                        role=role,
                        url=item["path"],
                        expected="Unknown: decide whether this role should see the page, then add a rule.",
                        actual=f"Page '{item['heading'] or item['title']}' opens for {role}, "
                        f"but is only linked from the {top} UI.",
                        check=None,
                        source="permissions",
                    )
                )

        for path, info in candidates:
            matrix[path][role] += " (should be denied)"
            confirmer.accept(
                Finding(
                    title=f"'{role}' can open {top}-only page {path}",
                    severity="critical",
                    category="permissions",
                    role=role,
                    url=path,
                    expected=f"A {role} gets 401/403 or is redirected away from {path}.",
                    actual=f"A {role} sees '{info['h1'] or info['title']}' (HTTP 200).",
                    check=Check("access_denied", path=path),
                    source="permissions",
                )
            )

    actions = {p: i["actions"] for p, i in crawls[top].items() if i["actions"]}
    result.permissions = {"roles": cfg.roles, "matrix": matrix, "admin_actions": actions}
    result.findings = confirmer.store.findings
    result.rejected = confirmer.rejected
    if llm:
        usage["cost_usd"] = round(cost_usd(llm.model, usage["input_tokens"], usage["output_tokens"]), 4)
    usage["seconds"] = round(time.monotonic() - started, 1)
    result.usage = usage
    result.stop_reason = "crawl complete"
    return result
