"""Evaluate qa-scout on the demo shop against the hidden answer key.

    python eval/run_eval.py                 # baseline (no LLM) + agent runs if Claude credentials exist
    python eval/run_eval.py --skip-llm      # deterministic baseline only (free, used in CI)
    python eval/run_eval.py --repeats 3     # repeat agent runs to see variance

What runs (each against a freshly started buggy shop):
  baseline     permissions mode with no LLM: crawler + oracles + rules
  permissions  permissions mode with Claude judging hidden pages
  explore      one explore run per area in GOALS, as customer and admin
  reproduce    the vague report "checkout total is wrong sometimes"

Prints a Markdown table for the README and writes eval/results/latest.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from eval.score import load_key, score  # noqa: E402
from eval.verify_generated_tests import DEMO_CREDS, start_shop  # noqa: E402
from qa_scout.agent import Agent  # noqa: E402
from qa_scout.config import Config  # noqa: E402
from qa_scout.models import Finding  # noqa: E402
from qa_scout.permissions import run_permissions  # noqa: E402

GOALS = [
    ("customer", "/products", "Product search: a customer searches for products by name"),
    (
        "customer",
        "/products",
        "Cart: add products, change quantities, apply discount code SAVE10, clear the cart",
    ),
    (
        "customer",
        "/products",
        "Checkout: a customer with items in the cart fills in the checkout form and orders",
    ),
    ("admin", "/admin/products", "Admin: manage products (add with validation, delete) and view orders"),
]
REPRO = "checkout total is wrong sometimes"


def has_claude_credentials() -> bool:
    return bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_AUTH_TOKEN")
        or Path.home().joinpath(".config", "anthropic").exists()
    )


def fresh_shop(port: int):
    return start_shop(port, fixed=False)


def summarise(name: str, findings: list[Finding], cost: float, seconds: float, extra: str = "") -> dict:
    s = score(findings)
    row = {
        "run": name,
        "bugs_found": len(s.found),
        "total_bugs": s.total_bugs,
        "recall": round(s.recall, 2),
        "false_alarms": len(s.false_alarms),
        "precision": round(s.precision, 2),
        "duplicates": s.duplicates,
        "needs_review": s.needs_review,
        "cost_usd": round(cost, 3),
        "seconds": round(seconds, 1),
        "found": sorted(s.found),
        "false_alarm_titles": s.false_alarms,
        "extra": extra,
    }
    print(
        f"  {name}: {len(s.found)}/{s.total_bugs} bugs, {len(s.false_alarms)} false alarm(s), "
        f"${cost:.2f}, {seconds:.0f}s {extra}"
    )
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-llm", action="store_true")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=30)
    ap.add_argument("--max-cost", type=float, default=1.50, help="USD cap per agent run")
    ap.add_argument("--effort", default="medium")
    args = ap.parse_args()

    os.environ.update(DEMO_CREDS)
    use_llm = not args.skip_llm and has_claude_credentials()
    if not args.skip_llm and not use_llm:
        print("No Claude credentials found: running the no-LLM baseline only.\n")

    port = 5201
    rows: list[dict] = []
    all_findings: list[Finding] = []
    total_cost = 0.0
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = pw.chromium.launch()

        def cfg_for() -> Config:
            cfg = Config.load(ROOT / "qa-scout.toml")
            cfg.base_url = f"http://127.0.0.1:{port}"
            cfg.state_dir = Path(tmp) / f"state-{time.monotonic_ns()}"
            cfg.max_steps, cfg.max_cost_usd, cfg.effort = args.max_steps, args.max_cost, args.effort
            return cfg

        def run_dir(name: str) -> Path:
            d = Path(tmp) / name
            d.mkdir(parents=True, exist_ok=True)
            return d

        quiet = lambda kind, text: None  # noqa: E731

        print("baseline (no LLM)")
        shop = fresh_shop(port)
        try:
            t0 = time.monotonic()
            r = run_permissions(browser, cfg_for(), run_dir("baseline"), llm=None, log=quiet)
            rows.append(
                summarise("baseline: crawler + oracles, no LLM", r.findings, 0, time.monotonic() - t0)
            )
        finally:
            shop.kill()

        if use_llm:
            from qa_scout.llm import ClaudeLLM

            for rep in range(1, args.repeats + 1):
                print(f"agent runs (repeat {rep}/{args.repeats})")
                rep_findings: list[Finding] = []
                rep_cost, rep_t0 = 0.0, time.monotonic()
                shop = fresh_shop(port)
                try:
                    cfg = cfg_for()
                    llm = ClaudeLLM(cfg.model, cfg.effort)
                    t0 = time.monotonic()
                    r = run_permissions(browser, cfg, run_dir(f"perm-{rep}"), llm=llm, log=quiet)
                    rep_findings += r.findings
                    rep_cost += r.usage.get("cost_usd", 0)
                    rows.append(
                        summarise(
                            f"permissions #{rep}",
                            r.findings,
                            r.usage.get("cost_usd", 0),
                            time.monotonic() - t0,
                        )
                    )
                    for role, start, goal in GOALS:
                        cfg = cfg_for()
                        t0 = time.monotonic()
                        r = Agent(
                            llm, browser, cfg, run_dir(f"explore-{rep}-{len(rows)}"), role, log=lambda s: None
                        ).run("explore", goal, start)
                        rep_findings += r.findings
                        rep_cost += r.usage["cost_usd"]
                        rows.append(
                            summarise(
                                f"explore #{rep} [{role}] {goal.split(':')[0]}",
                                r.findings,
                                r.usage["cost_usd"],
                                time.monotonic() - t0,
                                f"(steps {r.usage['steps']}, stop: {r.stop_reason})",
                            )
                        )
                    t0 = time.monotonic()
                    r = Agent(
                        llm, browser, cfg_for(), run_dir(f"repro-{rep}"), "customer", log=lambda s: None
                    ).run("reproduce", REPRO, "/products")
                    rep_cost += r.usage["cost_usd"]
                    rows.append(
                        summarise(
                            f"reproduce #{rep}: '{REPRO}'",
                            r.findings,
                            r.usage["cost_usd"],
                            time.monotonic() - t0,
                            f"(reproduced: {r.reproduced})",
                        )
                    )
                    rep_findings += r.findings
                finally:
                    shop.kill()
                # De-duplicate across runs of this repeat, then score the whole session.
                seen, unique = set(), []
                for f in rep_findings:
                    if f.fingerprint() not in seen:
                        seen.add(f.fingerprint())
                        f.id = f"R{rep}-{len(unique) + 1:03d}"
                        unique.append(f)
                rows.append(
                    summarise(f"TOTAL repeat #{rep} (all modes)", unique, rep_cost, time.monotonic() - rep_t0)
                )
                all_findings += unique
                total_cost += rep_cost
        browser.close()

    key = {b["id"]: b["title"] for b in load_key()}
    print("\n| Run | Bugs found | False alarms | Precision | Cost (USD) | Time |")
    print("|---|---|---|---|---|---|")
    for row in rows:
        print(
            f"| {row['run']} | {row['bugs_found']}/{row['total_bugs']} | {row['false_alarms']} | "
            f"{row['precision']:.0%} | ${row['cost_usd']:.2f} | {row['seconds']:.0f}s |"
        )
    best = max(rows, key=lambda r: r["bugs_found"])
    missed = [key[b] for b in key if b not in best["found"]]
    print(f"\nMissed by '{best['run']}': " + ("; ".join(missed) if missed else "none"))

    out = ROOT / "eval" / "results"
    out.mkdir(exist_ok=True)
    (out / "latest.json").write_text(
        json.dumps(
            {"date": time.strftime("%Y-%m-%d %H:%M"), "llm": use_llm, "effort": args.effort, "rows": rows},
            indent=2,
        )
    )
    print(f"\nSaved eval/results/latest.json (total API cost ${total_cost:.2f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
