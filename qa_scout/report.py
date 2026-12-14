"""Write the HTML report (and a Markdown bug report for reproduce mode)."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape

from .agent import RunResult
from .safety import redact

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _sorted(findings):
    return sorted(findings, key=lambda f: (f.status != "confirmed", SEVERITY_ORDER.get(f.severity, 9), f.id))


def write_html(result: RunResult, run_dir: Path, secrets: list[str] = ()) -> Path:
    env = Environment(
        loader=PackageLoader("qa_scout", "templates"), autoescape=select_autoescape(["html", "j2"])
    )
    findings = _sorted(result.findings)
    tests = {}
    for f in findings:
        tests[f.id] = {}
        for fmt, path in f.tests.items():
            p = Path(path)
            if p.exists():
                tests[f.id][fmt] = p.read_text()
    html = env.get_template("report.html.j2").render(
        r=result,
        findings=findings,
        tests=tests,
        confirmed=[f for f in findings if f.status == "confirmed"],
        suspected=[f for f in findings if f.status != "confirmed"],
    )
    out = run_dir / "report.html"
    out.write_text(redact(html, list(secrets)))
    return out


def write_repro_markdown(result: RunResult, run_dir: Path) -> Path:
    """A bug report you can paste into Jira/GitHub."""
    lines = [
        f"# Reproduction attempt: {result.goal}",
        "",
        f"**Reproduced:** {'yes' if result.reproduced else 'no'}  ",
        f"**Target:** {result.target} · **Role:** {result.role} · **Date:** {result.started_at}",
        "",
    ]
    if result.summary:
        lines += ["## Summary", result.summary, ""]
    for f in _sorted(result.findings):
        if f.source != "agent":
            continue
        lines += [f"## {f.title}", f"Severity: {f.severity} · Status: {f.status}", "", "### Steps"]
        lines += [f"{i}. {s.describe()}" for i, s in enumerate(f.steps, 1)]
        lines += ["", f"**Expected:** {f.expected}", "", f"**Actual:** {f.actual}", ""]
        lines += [f"![screenshot]({shot})" for shot in f.screenshots]
        if f.tests:
            lines += ["", "Regression test: " + ", ".join(f"`{p}`" for p in f.tests.values())]
        lines.append("")
    if not result.reproduced and result.plan:
        lines += ["## What was tried"] + [f"- {p['idea']}" for p in result.plan]
    out = run_dir / "repro.md"
    out.write_text("\n".join(lines) + "\n")
    return out
