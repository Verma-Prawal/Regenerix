"""Hand-written baseline suite for ClaimDesk (what a typical team writes by hand).

API tests run in-process (TestClient) when CLAIMDESK_INPROCESS=1, otherwise against BASE_URL.
UI tests need a running server at BASE_URL.
"""

import os

import httpx
import pytest

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8001")
HEADERS = {"X-API-Key": "demo-key"}


@pytest.fixture
def api():
    if os.getenv("CLAIMDESK_INPROCESS") == "1":
        os.environ.setdefault("CLAIMDESK_TEST_MODE", "1")
        os.environ.setdefault("CLAIMDESK_TODAY", "2026-06-30")
        from claimdesk.app import create_app
        from fastapi.testclient import TestClient

        with TestClient(create_app()) as client:
            yield client
    else:
        with httpx.Client(base_url=BASE_URL, timeout=10) as client:
            client.post("/api/test/reset")
            yield client


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser):
    httpx.post(f"{BASE_URL}/api/test/reset")
    context = browser.new_context()
    pg = context.new_page()
    pg.set_default_timeout(5000)
    yield pg
    context.close()
