"""Prove that generated tests are real regression tests:
every test must FAIL on the buggy shop and PASS on the fixed shop (SHOP_FIXED=1).

    python eval/verify_generated_tests.py                       # reference findings, both formats
    python eval/verify_generated_tests.py --findings runs/<id>/results.json --format playwright

Needs Node.js. Cypress also needs its binary (`npx cypress install`); if it is missing the
Cypress half is reported as skipped rather than failing silently.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qa_scout.config import Config  # noqa: E402
from qa_scout.models import Finding  # noqa: E402
from qa_scout.testgen import write_tests  # noqa: E402

DEMO_CREDS = {
    "APP_USER_CUSTOMER": "alice",
    "APP_PASSWORD_CUSTOMER": "alice-test-pw",
    "APP_USER_ADMIN": "admin",
    "APP_PASSWORD_ADMIN": "admin-test-pw",
}


def start_shop(port: int, fixed: bool) -> subprocess.Popen:
    env = {**os.environ, "SHOP_PORT": str(port), "SHOP_FIXED": "1" if fixed else "0"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "demo_shop.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/login", timeout=1)
            return proc
        except OSError:
            time.sleep(0.2)
    proc.kill()
    raise RuntimeError("demo shop did not start")


def run_playwright(out: Path, base_url: str) -> dict[str, bool]:
    env = {**os.environ, **DEMO_CREDS, "BASE_URL": base_url}
    proc = subprocess.run(
        ["npx", "playwright", "test", "--reporter=json", "--workers=2"],
        cwd=out,
        env=env,
        capture_output=True,
        text=True,
    )
    report = json.loads(proc.stdout)
    outcome: dict[str, bool] = {}

    def walk(suite):
        for spec in suite.get("specs", []):
            if not spec["file"].endswith(".setup.ts"):
                outcome[Path(spec["file"]).name] = spec["ok"]
        for child in suite.get("suites", []):
            walk(child)

    for suite in report.get("suites", []):
        walk(suite)
    return outcome


def cypress_available(out: Path) -> bool:
    return subprocess.run(["npx", "cypress", "verify"], cwd=out, capture_output=True).returncode == 0


def run_cypress(out: Path, base_url: str) -> dict[str, bool]:
    results = out / "cypress" / "results"
    shutil.rmtree(results, ignore_errors=True)
    env = {**os.environ, **DEMO_CREDS, "BASE_URL": base_url}
    subprocess.run(
        [
            "npx",
            "cypress",
            "run",
            "--reporter",
            "junit",
            "--reporter-options",
            f"mochaFile={results}/[hash].xml,toConsole=false",
        ],
        cwd=out,
        env=env,
        capture_output=True,
    )
    outcome: dict[str, bool] = {}
    for xml_file in results.glob("*.xml"):
        root = ET.parse(xml_file).getroot()
        spec = next((s.get("file") for s in root.iter("testsuite") if s.get("file")), xml_file.name)
        failures = sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in root.iter("testsuite"))
        tests = sum(int(s.get("tests", 0)) for s in root.iter("testsuite"))
        outcome[Path(spec).name] = failures == 0 and tests > 0
    return outcome


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--findings", default=str(ROOT / "eval" / "fixtures" / "reference_findings.json"))
    ap.add_argument("--out", default=str(ROOT / "tests" / "generated"))
    ap.add_argument("--format", choices=["cypress", "playwright", "both"], default="both")
    ap.add_argument(
        "--require-cypress", action="store_true", help="fail instead of skipping if Cypress is missing"
    )
    args = ap.parse_args()

    data = json.loads(Path(args.findings).read_text())
    findings = [Finding.from_dict(f) for f in data["findings"]]
    cfg = Config.load(ROOT / "qa-scout.toml")
    out = Path(args.out)
    formats = ("cypress", "playwright") if args.format == "both" else (args.format,)
    write_tests(findings, cfg, out, formats)
    if not (out / "node_modules").exists():
        subprocess.run(["npm", "install", "--no-audit", "--no-fund"], cwd=out, check=True)

    runners = {"playwright": run_playwright, "cypress": run_cypress}
    buggy, fixed = start_shop(5101, False), start_shop(5102, True)
    ok = True
    try:
        for fmt in formats:
            if fmt == "cypress" and not cypress_available(out):
                if args.require_cypress:
                    print("cypress: binary not installed and --require-cypress was given")
                    ok = False
                    continue
                print(
                    "cypress: SKIPPED (Cypress binary not installed; run `npx cypress install`). CI runs it."
                )
                continue
            on_buggy = runners[fmt](out, "http://127.0.0.1:5101")
            on_fixed = runners[fmt](out, "http://127.0.0.1:5102")
            print(f"\n{fmt}: {len(on_buggy)} generated tests")
            print(f"  {'test file':<60} {'buggy shop':<12} fixed shop")
            for name in sorted(set(on_buggy) | set(on_fixed)):
                b, f = on_buggy.get(name), on_fixed.get(name)
                good = b is False and f is True
                ok &= good
                print(
                    f"  {name:<60} {'FAIL' if b is False else 'PASS' if b else 'missing':<12} "
                    f"{'PASS' if f else 'FAIL' if f is False else 'missing'}  {'ok' if good else '<-- WRONG'}"
                )
            if not on_buggy:
                ok = False
                print("  no test results found")
    finally:
        buggy.kill()
        fixed.kill()
    print("\nAll generated tests fail on the bug and pass on the fix." if ok else "\nSome tests misbehaved.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
