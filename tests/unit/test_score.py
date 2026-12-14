import json
from pathlib import Path

from eval.score import load_key, score
from qa_scout.models import Check, Finding

REF = Path(__file__).parents[2] / "eval" / "fixtures" / "reference_findings.json"


def test_reference_findings_find_every_planted_bug_once():
    findings = [Finding.from_dict(f) for f in json.loads(REF.read_text())["findings"]]
    s = score(findings)
    assert s.recall == 1.0 and s.precision == 1.0 and not s.false_alarms and s.duplicates == 0
    assert set(s.found) == {b["id"] for b in load_key()}


def test_unmatched_confirmed_finding_is_a_false_alarm_and_suspected_is_not_counted():
    fake = Finding(
        "Logo is blurry",
        "low",
        "other",
        "customer",
        "/about",
        "sharp",
        "blurry",
        status="confirmed",
        id="F-1",
    )
    review = Finding(
        "Maybe slow", "low", "performance", "customer", "/orders", "fast", "slow", status="suspected"
    )
    s = score([fake, review])
    assert s.false_alarms == ["F-1: Logo is blurry"] and s.needs_review == 1 and s.recall == 0


def test_two_findings_for_same_bug_count_as_duplicate():
    f = Finding(
        "Customer can open admin orders",
        "critical",
        "permissions",
        "customer",
        "/admin/orders",
        "403",
        "200",
        check=Check("access_denied", path="/admin/orders"),
        status="confirmed",
    )
    s = score([f, Finding.from_dict(f.to_dict())])
    assert s.duplicates == 1 and len(s.found) == 1
