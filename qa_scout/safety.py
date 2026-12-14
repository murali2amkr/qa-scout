"""Safety rails. These are enforced in code, not by asking the model nicely.

* allowed domains  - every browser request is checked; anything off-site is aborted
* production guard - refuse to run against URLs that look like production
* dry-run          - only GET requests reach the server (enforced at the network layer)
* blocked patterns - payment / email endpoints are never called, even outside dry-run
* budget           - hard limits on steps, wall-clock time and API cost
"""

from __future__ import annotations

import fnmatch
import ipaddress
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

SAFE_HOST_HINTS = ("test", "staging", "stage", "dev", "qa", "sandbox", "uat", "preview", "demo", "local")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SafetyError(RuntimeError):
    pass


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def is_allowed_url(url: str, allowed_domains: list[str]) -> bool:
    """True if url's host is an allowed domain or a subdomain of one. Non-http(s) URLs are allowed
    only for harmless schemes the browser uses internally (data:, blob:, about:)."""
    scheme = urlparse(url).scheme
    if scheme in ("data", "blob", "about"):
        return True
    if scheme not in ("http", "https"):
        return False
    host = host_of(url)
    for domain in allowed_domains:
        domain = domain.lower().lstrip("*.")
        if host == domain or host.endswith("." + domain):
            return True
    return False


def looks_like_production(url: str) -> bool:
    host = host_of(url)
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback)
    except ValueError:
        pass
    labels = host.replace("-", ".").split(".")
    return not any(hint in label for label in labels for hint in SAFE_HOST_HINTS)


def check_target(url: str, allowed_domains: list[str], allow_production: bool = False) -> None:
    """Called once before any run. Raises SafetyError instead of quietly continuing."""
    if not is_allowed_url(url, allowed_domains):
        raise SafetyError(f"{url} is not in allowed_domains {allowed_domains}. Add it to qa-scout.toml.")
    if looks_like_production(url) and not allow_production:
        raise SafetyError(
            f"{url} looks like a production site. qa-scout is meant for test/staging environments "
            "with test accounts. Re-run with --allow-production only if you are sure."
        )


def blocked_reason(
    url: str, method: str, allowed_domains: list[str], blocked_patterns: list[str], dry_run: bool
) -> str | None:
    """Why a browser request must be blocked, or None if it may go through."""
    if not is_allowed_url(url, allowed_domains):
        return f"off-site request to {host_of(url)} (not in allowed_domains)"
    for pattern in blocked_patterns:
        if fnmatch.fnmatch(url, pattern):
            return f"matches blocked pattern {pattern!r} (payments/emails are never sent)"
    if dry_run and method.upper() in WRITE_METHODS:
        return f"{method} blocked by --dry-run (read-only mode)"
    return None


def redact(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "***")
    return text


# Price per million tokens (USD). Check current pricing before relying on these.
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
}


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0
) -> float:
    p = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (
        input_tokens * p["input"]
        + output_tokens * p["output"]
        + cache_write * p["cache_write"]
        + cache_read * p["cache_read"]
    ) / 1_000_000


@dataclass
class Budget:
    max_steps: int
    max_seconds: float
    max_cost_usd: float
    steps: int = 0
    cost: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    llm_calls: int = 0
    started: float = field(default_factory=time.monotonic)

    def add_usage(self, model: str, usage: dict[str, int]) -> None:
        self.llm_calls += 1
        self.input_tokens += usage.get("input_tokens", 0)
        self.output_tokens += usage.get("output_tokens", 0)
        self.cost += cost_usd(
            model,
            usage.get("input_tokens", 0),
            usage.get("output_tokens", 0),
            usage.get("cache_creation_input_tokens", 0),
            usage.get("cache_read_input_tokens", 0),
        )

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def exceeded(self) -> str | None:
        if self.steps >= self.max_steps:
            return f"step limit reached ({self.max_steps} steps)"
        if self.elapsed() >= self.max_seconds:
            return f"time limit reached ({self.max_seconds:.0f}s)"
        if self.cost >= self.max_cost_usd:
            return f"cost limit reached (${self.cost:.2f} of ${self.max_cost_usd:.2f})"
        return None

    def summary(self) -> dict:
        return {
            "steps": self.steps,
            "llm_calls": self.llm_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost, 4),
            "seconds": round(self.elapsed(), 1),
        }
