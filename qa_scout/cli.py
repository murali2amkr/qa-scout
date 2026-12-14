"""Command line interface.

qa-scout login [--role R]                      log in with env credentials, save session(s)
qa-scout login-manual --role R                 log in by hand in a real browser (SSO / MFA)
qa-scout explore <url> --goal "..." --role R   exploratory testing of one area
qa-scout permissions [url]                     compare what each role can see
qa-scout reproduce "<bug report>" [--url U]    try to reproduce a vague bug report
qa-scout gen-tests <results.json> --format F   (re)generate tests from a saved run
qa-scout report <results.json>                 (re)build the HTML report
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from . import auth
from .agent import Agent, RunResult
from .config import Config
from .permissions import run_permissions
from .report import write_html, write_repro_markdown
from .safety import SafetyError, check_target
from .testgen import write_tests


def _load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env support (KEY=VALUE lines) so secrets never need to be typed on the command line."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _config(args) -> Config:
    cfg = Config.load(args.config)
    url = getattr(args, "url", None)
    if url:
        u = urlparse(url)
        cfg.base_url = f"{u.scheme}://{u.netloc}"
    for name in ("max_steps", "max_minutes", "max_cost_usd"):
        value = getattr(args, name, None)
        if value is not None:
            setattr(cfg, name, value)
    if getattr(args, "effort", None):
        cfg.effort = args.effort
    return cfg


def _start_path(url: str | None) -> str:
    if not url:
        return "/"
    u = urlparse(url)
    return (u.path or "/") + (f"?{u.query}" if u.query else "")


def _run_dir(mode: str) -> Path:
    d = Path("runs") / f"{time.strftime('%Y%m%d-%H%M%S')}-{mode}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _llm(cfg: Config, required: bool = True):
    has_creds = (
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        or os.environ.get("ANTHROPIC_PROFILE")
        or Path.home().joinpath(".config", "anthropic").exists()
    )
    if not has_creds:
        if required:
            sys.exit(
                "No Claude credentials. Run `ant auth login` or set ANTHROPIC_API_KEY (see .env.example)."
            )
        return None
    from .llm import ClaudeLLM

    return ClaudeLLM(cfg.model, cfg.effort)


def _finish(result: RunResult, cfg: Config, run_dir: Path, formats: tuple[str, ...], out: Path) -> None:
    tests = write_tests(result.findings, cfg, out, formats)
    result.save(run_dir)
    report = write_html(result, run_dir, cfg.secrets())
    if result.mode == "reproduce":
        print(f"Bug report:  {write_repro_markdown(result, run_dir)}")
    confirmed = [f for f in result.findings if f.status == "confirmed"]
    print(
        f"\n{len(confirmed)} confirmed finding(s), {len(result.findings) - len(confirmed)} to review, "
        f"{len(result.rejected)} disproved by replay. Cost ${result.usage.get('cost_usd', 0):.2f}."
    )
    for f in confirmed:
        print(f"  [{f.severity:>8}] {f.id} {f.title}")
    print(f"Tests:       {len(tests)} written to {out}")
    print(f"Report:      {report}")


def _formats(value: str) -> tuple[str, ...]:
    return ("cypress", "playwright") if value == "both" else (value,)


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    ap = argparse.ArgumentParser(
        prog="qa-scout", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--config", default="qa-scout.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def run_options(p):
        p.add_argument(
            "--format",
            choices=["cypress", "playwright", "both"],
            default="cypress",
            help="framework for generated tests (default: cypress)",
        )
        p.add_argument("--out", default="tests/generated", help="where generated tests are written")
        p.add_argument("--dry-run", action="store_true", help="read-only: block every non-GET request")
        p.add_argument(
            "--allow-production", action="store_true", help="allow a URL that looks like production"
        )
        p.add_argument("--max-steps", type=int, dest="max_steps")
        p.add_argument("--max-minutes", type=float, dest="max_minutes")
        p.add_argument("--max-cost", type=float, dest="max_cost_usd", help="USD limit for API spend")
        p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
        p.add_argument("--headed", action="store_true", help="show the browser window")

    p = sub.add_parser("login", help="log in with env credentials and save the session")
    p.add_argument("--role", help="default: every role in the config")
    p = sub.add_parser("login-manual", help="log in by hand (SSO/MFA) and save the session")
    p.add_argument("--role", required=True)
    p.add_argument("--url")

    p = sub.add_parser("explore", help="explore an area of the app like a manual tester")
    p.add_argument("url")
    p.add_argument("--goal", required=True, help="user story or area to test")
    p.add_argument("--role")
    run_options(p)

    p = sub.add_parser("permissions", help="compare what each role can see")
    p.add_argument("url", nargs="?")
    p.add_argument("--no-llm", action="store_true", help="use rules and heuristics only")
    run_options(p)

    p = sub.add_parser("reproduce", help="try to reproduce a vague bug report")
    p.add_argument("report_text")
    p.add_argument("--url")
    p.add_argument("--role")
    run_options(p)

    p = sub.add_parser("gen-tests", help="generate tests from a saved results.json")
    p.add_argument("results")
    p.add_argument("--format", choices=["cypress", "playwright", "both"], default="cypress")
    p.add_argument("--out", default="tests/generated")

    p = sub.add_parser("report", help="rebuild the HTML report from a saved results.json")
    p.add_argument("results")

    args = ap.parse_args(argv)
    cfg = _config(args)

    if args.cmd in ("gen-tests", "report"):
        path = Path(args.results)
        result = RunResult.from_dict(json.loads(path.read_text()))
        if args.cmd == "gen-tests":
            written = write_tests(result.findings, cfg, Path(args.out), _formats(args.format))
            result.save(path.parent)
            print(f"{len(written)} test file(s) written to {args.out}")
        else:
            print(write_html(result, path.parent, cfg.secrets()))
        return 0

    try:
        check_target(cfg.base_url, cfg.allowed_domains, getattr(args, "allow_production", False))
    except SafetyError as exc:
        print(f"Refusing to run: {exc}", file=sys.stderr)
        return 2

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        if args.cmd == "login-manual":
            print(f"Saved session: {auth.login_manual(pw, cfg, args.role)}")
            return 0
        browser = pw.chromium.launch(headless=not getattr(args, "headed", False))
        try:
            if args.cmd == "login":
                for role in [args.role] if args.role else cfg.roles:
                    print(f"{role}: saved session {auth.login(browser, cfg, role)}")
                return 0

            run_dir = _run_dir(args.cmd)
            if args.cmd == "explore":
                agent = Agent(_llm(cfg), browser, cfg, run_dir, args.role or cfg.default_role, args.dry_run)
                result = agent.run("explore", args.goal, _start_path(args.url))
            elif args.cmd == "reproduce":
                agent = Agent(_llm(cfg), browser, cfg, run_dir, args.role or cfg.default_role, args.dry_run)
                result = agent.run("reproduce", args.report_text, _start_path(args.url))
            else:
                llm = None if args.no_llm else _llm(cfg, required=False)
                result = run_permissions(browser, cfg, run_dir, llm)
            result.dry_run = args.dry_run
            _finish(result, cfg, run_dir, _formats(args.format), Path(args.out))
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
