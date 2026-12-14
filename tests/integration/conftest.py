"""Integration fixtures: run the demo shop in a background thread and give tests a real browser."""

from __future__ import annotations

import socket
import threading

import pytest
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from demo_shop.app import app, reset_data
from qa_scout.config import Config


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def shop_url():
    port = _free_port()
    server = make_server("127.0.0.1", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    server.shutdown()


@pytest.fixture(autouse=True)
def _shop_env(monkeypatch):
    monkeypatch.setenv("SHOP_SLOW_SECONDS", "2.5")
    monkeypatch.setenv("APP_USER_CUSTOMER", "alice")
    monkeypatch.setenv("APP_PASSWORD_CUSTOMER", "alice-test-pw")
    monkeypatch.setenv("APP_USER_ADMIN", "admin")
    monkeypatch.setenv("APP_PASSWORD_ADMIN", "admin-test-pw")
    reset_data()


@pytest.fixture
def cfg(shop_url, tmp_path):
    c = Config.load("qa-scout.toml")
    c.base_url = shop_url
    c.state_dir = tmp_path / ".qa-scout"
    return c


@pytest.fixture(scope="session")
def pw_browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()
