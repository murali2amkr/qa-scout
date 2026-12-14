"""End-to-end CLI checks that need no API key."""

import json
import subprocess
import sys


def run(args, cwd, env=None):
    return subprocess.run(
        [sys.executable, "-m", "qa_scout.cli", *args], cwd=cwd, capture_output=True, text=True, env=env
    )


def test_refuses_production_like_url(tmp_path):
    (tmp_path / "qa-scout.toml").write_text('allowed_domains = ["shop.com"]\n')
    r = run(["explore", "https://www.shop.com", "--goal", "x"], tmp_path)
    assert r.returncode == 2 and "production" in r.stderr


def test_refuses_off_list_domain(tmp_path):
    r = run(["permissions", "https://other.test"], tmp_path)
    assert r.returncode == 2 and "allowed_domains" in r.stderr


def test_report_and_gen_tests_from_saved_results(tmp_path):
    from pathlib import Path

    ref = json.loads((Path(__file__).parents[2] / "eval/fixtures/reference_findings.json").read_text())
    run_dir = tmp_path / "runs" / "x"
    run_dir.mkdir(parents=True)
    (run_dir / "results.json").write_text(
        json.dumps(
            {
                "mode": "explore",
                "goal": "g",
                "role": "customer",
                "target": "http://127.0.0.1:5000",
                "findings": ref["findings"],
                "usage": {"cost_usd": 0.42},
            }
        )
    )
    r = run(
        [
            "gen-tests",
            str(run_dir / "results.json"),
            "--format",
            "playwright",
            "--out",
            str(tmp_path / "gen"),
        ],
        tmp_path,
    )
    assert r.returncode == 0 and "9 test file(s)" in r.stdout
    r = run(["report", str(run_dir / "results.json")], tmp_path)
    html = (run_dir / "report.html").read_text()
    assert r.returncode == 0 and "SAVE10" in html and "$0.42" in html and "toHaveText" in html
