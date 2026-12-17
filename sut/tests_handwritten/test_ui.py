import pytest
from conftest import BASE_URL
from playwright.sync_api import expect


@pytest.mark.ui
def test_lookup_policy(page):
    page.goto(BASE_URL + "/")
    page.fill("#lookup-policy", "POL-1001")
    page.click("#lookup-btn")
    expect(page.locator("#policy-details")).to_contain_text("Asha Rao")


@pytest.mark.ui
def test_file_small_claim(page):
    page.goto(BASE_URL + "/")
    page.fill("#claim-policy", "POL-1001")
    page.fill("#claim-amount", "2500")
    page.fill("#claim-date", "2026-06-01")
    page.fill("#claim-description", "Rear bumper damaged in a parking lot")
    page.click("#submit-claim")
    expect(page.locator("#claim-result")).to_contain_text("submitted")


@pytest.mark.ui
def test_missing_fields(page):
    page.goto(BASE_URL + "/")
    page.click("#submit-claim")
    expect(page.locator("#claim-result")).to_contain_text("Please fill in")
