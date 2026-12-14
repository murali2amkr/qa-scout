"""Plain data types shared by every part of qa-scout.

The key idea: the agent never writes free-form selectors or test code. It acts through
structured *locators* (role / label / test id / text) and describes the bug's oracle as a
structured *check*. Because these are data, they can be replayed to confirm a bug and
rendered into Cypress or Playwright code deterministically.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

LOCATOR_KINDS = ("role", "label", "testid", "text", "placeholder")
CHECK_TYPES = {
    # type: (needs locator, needs expected, needs path)
    "text_equals": (True, True, False),  # element text equals expected
    "text_contains": (True, True, False),  # element text contains expected
    "visible": (True, False, False),  # element should be visible (e.g. a validation error)
    "not_visible": (True, False, False),  # element should be gone (e.g. cart line after clear)
    "status_ok": (False, False, True),  # GET path should not return 5xx
    "access_denied": (False, False, True),  # this role should NOT be able to open path
    "max_load_ms": (False, True, True),  # path should load within expected ms
    "images_have_alt": (False, False, True),  # every <img> on path has an alt attribute
    "no_console_errors": (False, False, False),  # after the steps, no console errors
}
SEVERITIES = ("critical", "high", "medium", "low")
CATEGORIES = ("functional", "validation", "error", "accessibility", "performance", "permissions", "other")


class ValidationError(ValueError):
    pass


@dataclass
class Locator:
    by: str
    value: str
    name: str | None = None  # accessible name, only for by="role"

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Locator | None:
        if not d:
            return None
        loc = cls(by=str(d.get("by", "")), value=str(d.get("value", "")), name=d.get("name"))
        loc.validate()
        return loc

    def validate(self) -> None:
        if self.by not in LOCATOR_KINDS:
            raise ValidationError(f"locator.by must be one of {LOCATOR_KINDS}, got {self.by!r}")
        if not self.value:
            raise ValidationError("locator.value is required")
        if self.by == "role" and not re.fullmatch(r"[a-z]+", self.value):
            raise ValidationError(f"role must be an ARIA role like 'button', got {self.value!r}")

    def describe(self) -> str:
        if self.by == "role":
            return f"{self.value} {self.name!r}" if self.name else self.value
        return f"{self.by} {self.value!r}"


@dataclass
class Step:
    """One browser action the agent performed. Steps are the raw material for tests."""

    n: int
    action: str  # navigate | click | fill | select
    url: str
    locator: Locator | None = None
    value: str | None = None
    ok: bool = True
    note: str = ""

    def describe(self) -> str:
        if self.action == "navigate":
            return f"Open {self.value}"
        target = self.locator.describe() if self.locator else "?"
        if self.action == "fill":
            return f"Type {self.value!r} into {target}"
        if self.action == "select":
            return f"Select {self.value!r} in {target}"
        return f"Click {target}"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Step:
        return cls(
            n=d["n"],
            action=d["action"],
            url=d.get("url", ""),
            locator=Locator.from_dict(d.get("locator")),
            value=d.get("value"),
            ok=d.get("ok", True),
            note=d.get("note", ""),
        )


@dataclass
class Check:
    """A machine-checkable statement of the *expected* behaviour. The bug is that it fails."""

    type: str
    locator: Locator | None = None
    expected: str | None = None
    path: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Check | None:
        if not d:
            return None
        check = cls(
            type=str(d.get("type", "")),
            locator=Locator.from_dict(d.get("locator")),
            expected=None if d.get("expected") is None else str(d["expected"]),
            path=d.get("path"),
        )
        check.validate()
        return check

    def validate(self) -> None:
        if self.type not in CHECK_TYPES:
            raise ValidationError(f"check.type must be one of {sorted(CHECK_TYPES)}, got {self.type!r}")
        needs_loc, needs_expected, needs_path = CHECK_TYPES[self.type]
        if needs_loc and not self.locator:
            raise ValidationError(f"check {self.type} needs a locator")
        if needs_expected and self.expected in (None, ""):
            raise ValidationError(f"check {self.type} needs 'expected'")
        if needs_path and not self.path:
            raise ValidationError(f"check {self.type} needs 'path'")
        if self.type == "max_load_ms" and not str(self.expected).isdigit():
            raise ValidationError("max_load_ms expects a whole number of milliseconds")

    def describe(self) -> str:
        t, loc = self.type, self.locator.describe() if self.locator else ""
        return {
            "text_equals": f"{loc} shows exactly {self.expected!r}",
            "text_contains": f"{loc} contains {self.expected!r}",
            "visible": f"{loc} is visible",
            "not_visible": f"{loc} is not visible",
            "status_ok": f"{self.path} responds without a server error",
            "access_denied": f"{self.path} is not accessible for this role",
            "max_load_ms": f"{self.path} loads in under {self.expected} ms",
            "images_have_alt": f"every image on {self.path} has alt text",
            "no_console_errors": "no JavaScript errors in the console",
        }[t]


@dataclass
class Finding:
    title: str
    severity: str
    category: str
    role: str
    url: str
    expected: str
    actual: str
    steps: list[Step] = field(default_factory=list)
    check: Check | None = None
    source: str = "agent"  # agent | oracle | permissions
    status: str = "suspected"  # suspected -> confirmed | not_reproduced
    screenshots: list[str] = field(default_factory=list)
    tests: dict[str, str] = field(default_factory=dict)  # format -> file path
    id: str = ""

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            self.severity = "medium"
        if self.category not in CATEGORIES:
            self.category = "other"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Finding:
        d = dict(d)
        d["steps"] = [Step.from_dict(s) for s in d.get("steps", [])]
        d["check"] = Check.from_dict(d.get("check"))
        return cls(**d)

    def fingerprint(self) -> str:
        """Used to de-duplicate findings: same check on the same thing is the same bug."""
        if self.check:
            c = self.check
            target = c.locator.describe() if c.locator else ""
            role = self.role if c.type == "access_denied" else ""
            return f"{c.type}|{c.path or ''}|{target}|{c.expected or ''}|{role}"
        return f"{self.category}|{self.url}|{self.title.lower()}"
