"""Score findings against the hidden answer key.

A finding matches a planted bug when its URL/path matches one of the bug's URL patterns AND its
text mentions one of the bug's keywords. Each finding counts for at most one bug (best match).
Only *confirmed* findings count; a confirmed finding that matches no bug is a false alarm.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from qa_scout.models import Finding

KEY = Path(__file__).parent / "answer_key.json"


def load_key(path: Path = KEY) -> list[dict]:
    return json.loads(path.read_text())["bugs"]


def _text(f: Finding) -> str:
    parts = [f.title, f.expected, f.actual, f.category]
    if f.check:
        parts += [f.check.describe(), f.check.path or ""]
    return " ".join(parts).lower()


def match(f: Finding, bug: dict) -> int:
    """0 = no match, otherwise the number of keyword hits (higher is a better match)."""
    urls = [f.url or ""] + ([f.check.path] if f.check and f.check.path else []) + [s.url for s in f.steps]
    if not any(pattern in u for pattern in bug["match"]["url"] for u in urls):
        return 0
    text = _text(f)
    return sum(1 for kw in bug["match"]["keywords"] if kw.lower() in text)


@dataclass
class Score:
    found: dict[str, list[str]] = field(default_factory=dict)  # bug id -> finding ids
    false_alarms: list[str] = field(default_factory=list)
    duplicates: int = 0
    needs_review: int = 0
    total_bugs: int = 0

    @property
    def recall(self) -> float:
        return len(self.found) / self.total_bugs if self.total_bugs else 0.0

    @property
    def precision(self) -> float:
        hits = sum(len(v) for v in self.found.values())
        total = hits + len(self.false_alarms)
        return hits / total if total else 1.0


def score(findings: list[Finding], bugs: list[dict] | None = None) -> Score:
    bugs = bugs if bugs is not None else load_key()
    result = Score(total_bugs=len(bugs))
    for f in findings:
        if f.status != "confirmed":
            result.needs_review += 1
            continue
        best = max(bugs, key=lambda b: match(f, b))
        if match(f, best) == 0:
            result.false_alarms.append(f"{f.id}: {f.title}")
            continue
        if best["id"] in result.found:
            result.duplicates += 1
        result.found.setdefault(best["id"], []).append(f.id)
    return result
