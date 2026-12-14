"""Configuration: a small TOML file for settings and environment variables for secrets."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = "qa-scout.toml"


@dataclass
class Credentials:
    username: str
    password: str

    def __repr__(self) -> str:  # never print a password, even by accident
        return f"Credentials(username={self.username!r}, password='***')"


@dataclass
class Config:
    base_url: str = "http://127.0.0.1:5000"
    allowed_domains: list[str] = field(default_factory=lambda: ["127.0.0.1", "localhost"])
    roles: list[str] = field(default_factory=lambda: ["user"])
    default_role: str = "user"
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    login_path: str = "/login"
    username_label: str = "Username"
    password_label: str = "Password"
    submit_button: str = "Log in"
    max_steps: int = 40
    max_minutes: float = 10
    max_cost_usd: float = 2.0
    slow_page_ms: int = 2000
    blocked_url_patterns: list[str] = field(default_factory=list)
    permission_rules: dict[str, list[str]] = field(default_factory=dict)
    state_dir: Path = Path(".qa-scout")

    @classmethod
    def load(cls, path: str | Path | None = None) -> Config:
        path = Path(path or DEFAULT_CONFIG)
        data = tomllib.loads(path.read_text()) if path.exists() else {}
        model = data.get("model", {})
        login = data.get("login", {})
        limits = data.get("limits", {})
        safety = data.get("safety", {})
        cfg = cls()
        cfg.base_url = data.get("base_url", cfg.base_url).rstrip("/")
        cfg.allowed_domains = data.get("allowed_domains", cfg.allowed_domains)
        cfg.roles = data.get("roles", cfg.roles)
        cfg.default_role = data.get("default_role", cfg.roles[-1])
        cfg.model = model.get("name", cfg.model)
        cfg.effort = model.get("effort", cfg.effort)
        cfg.login_path = login.get("path", cfg.login_path)
        cfg.username_label = login.get("username_label", cfg.username_label)
        cfg.password_label = login.get("password_label", cfg.password_label)
        cfg.submit_button = login.get("submit_button", cfg.submit_button)
        cfg.max_steps = int(limits.get("max_steps", cfg.max_steps))
        cfg.max_minutes = float(limits.get("max_minutes", cfg.max_minutes))
        cfg.max_cost_usd = float(limits.get("max_cost_usd", cfg.max_cost_usd))
        cfg.slow_page_ms = int(data.get("oracles", {}).get("slow_page_ms", cfg.slow_page_ms))
        cfg.blocked_url_patterns = safety.get("blocked_url_patterns", [])
        cfg.permission_rules = data.get("permissions", {}).get("expect", {})
        return cfg

    def url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base_url + "/" + path.lstrip("/")

    def credentials(self, role: str) -> Credentials | None:
        """Credentials for a role from env vars: APP_USER_<ROLE>, falling back to APP_USER."""
        key = role.upper().replace("-", "_")
        user = os.environ.get(f"APP_USER_{key}") or os.environ.get("APP_USER")
        password = os.environ.get(f"APP_PASSWORD_{key}") or os.environ.get("APP_PASSWORD")
        if user and password:
            return Credentials(user, password)
        return None

    def secrets(self) -> list[str]:
        """Every password we know about, so they can be redacted from logs and reports."""
        values = [os.environ.get("APP_PASSWORD", ""), os.environ.get("ANTHROPIC_API_KEY", "")]
        values += [os.environ.get(f"APP_PASSWORD_{r.upper().replace('-', '_')}", "") for r in self.roles]
        return [v for v in values if v]

    def auth_file(self, role: str) -> Path:
        return self.state_dir / "auth" / f"{role}.json"

    def lower_roles(self) -> list[str]:
        """All roles except the most privileged one (the first in the list)."""
        return self.roles[1:]
