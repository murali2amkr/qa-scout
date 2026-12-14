"""Login and saved sessions (Playwright storageState), one file per role.

* `login(role)`        - log in once with test credentials from env vars and save the session
* `login_manual(role)` - open a real browser window for SSO/MFA; you log in by hand; we save it
* `ensure(role)`       - reuse the saved session if it still works, otherwise log in again

Session files hold cookies, never passwords. They live in .qa-scout/auth/ (git-ignored, chmod 600).
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from playwright.sync_api import Browser as PWBrowser
from playwright.sync_api import TimeoutError as PWTimeout

from .config import Config


class AuthError(RuntimeError):
    pass


def is_login_url(cfg: Config, url: str) -> bool:
    return urlparse(url).path.rstrip("/") == cfg.login_path.rstrip("/")


def _save_state(context, cfg: Config, role: str) -> str:
    path = cfg.auth_file(role)
    path.parent.mkdir(parents=True, exist_ok=True)
    context.storage_state(path=str(path))
    os.chmod(path, 0o600)
    return str(path)


def login(pw_browser: PWBrowser, cfg: Config, role: str) -> str:
    """Log in with APP_USER_<ROLE>/APP_PASSWORD_<ROLE> and save the session. Returns the file path."""
    creds = cfg.credentials(role)
    if not creds:
        raise AuthError(
            f"No credentials for role '{role}'. Set APP_USER_{role.upper()} and APP_PASSWORD_{role.upper()}, "
            f"or run: qa-scout login-manual --role {role}"
        )
    context = pw_browser.new_context()
    try:
        page = context.new_page()
        page.goto(cfg.url(cfg.login_path))
        page.get_by_label(cfg.username_label, exact=True).fill(creds.username)
        page.get_by_label(cfg.password_label, exact=True).fill(creds.password)
        page.get_by_role("button", name=cfg.submit_button, exact=True).click()
        page.wait_for_load_state("load")
        if is_login_url(cfg, page.url):
            raise AuthError(
                f"Login failed for role '{role}' (still on the login page). Check the credentials."
            )
        return _save_state(context, cfg, role)
    finally:
        context.close()


def session_is_valid(pw_browser: PWBrowser, cfg: Config, role: str) -> bool:
    path = cfg.auth_file(role)
    if not path.exists():
        return False
    context = pw_browser.new_context(storage_state=str(path))
    try:
        page = context.new_page()
        page.goto(cfg.url("/"))
        return not is_login_url(cfg, page.url)
    finally:
        context.close()


def ensure(pw_browser: PWBrowser, cfg: Config, role: str) -> str:
    """Return a path to a working session file for `role`, logging in only when needed."""
    if session_is_valid(pw_browser, cfg, role):
        return str(cfg.auth_file(role))
    return login(pw_browser, cfg, role)


def login_manual(playwright, cfg: Config, role: str, timeout_minutes: float = 5) -> str:
    """Open a visible browser on the login page. The tester completes SSO/MFA by hand.
    As soon as the browser leaves the login page, the session is saved."""
    browser = playwright.chromium.launch(headless=False)
    try:
        context = browser.new_context()
        page = context.new_page()
        page.goto(cfg.url(cfg.login_path))
        print(
            f"Log in as '{role}' in the browser window (SSO/MFA is fine). "
            f"Waiting up to {timeout_minutes} min..."
        )
        app_host = urlparse(cfg.base_url).hostname

        def back_in_app(url: str) -> bool:  # SSO may bounce through another host first
            return urlparse(url).hostname == app_host and not is_login_url(cfg, url)

        try:
            page.wait_for_url(back_in_app, timeout=timeout_minutes * 60_000)
        except PWTimeout as exc:
            raise AuthError("Timed out waiting for login to finish.") from exc
        page.wait_for_load_state("load")
        return _save_state(context, cfg, role)
    finally:
        browser.close()
