import json
from pathlib import Path

import pytest

from regenerix.gen_ui import compile_scenario, generate_ui_tests, resolve_target
from regenerix.healing import HealRecorder, LocatorNotFound, SmartUI, apply_heals, build_selector, decide, rank_candidates, score
from regenerix.healing.fingerprint import DOM_JS
from regenerix.stories import Scenario, Step, Story

CATALOG = {
    "amount_input": {"selector": "#a", "role": "textbox", "fingerprint": {"role": "textbox", "label": "Amount"}},
    "claim_amount_input": {"selector": "#b", "role": "textbox", "fingerprint": {"role": "textbox", "label": "Amount paid"}},
    "submit_button": {"selector": "#s", "role": "button", "fingerprint": {"role": "button", "text": "Submit claim"}},
    "result_region": {"selector": "#r", "role": "status", "fingerprint": {"role": "status", "aria_label": "Claim result"}},
}


def test_resolve_prefers_exact_and_refuses_ambiguity():
    assert resolve_target("Amount", "fill", CATALOG) == "amount_input"
    assert resolve_target("Submit", "click", CATALOG) == "submit_button"  # unique prefix
    assert resolve_target("Amount p", "fill", CATALOG) == "claim_amount_input"
    assert resolve_target("Submit claim", "fill", CATALOG) is None  # a button cannot be filled
    cat = {**CATALOG, "x": {"role": "textbox", "fingerprint": {"role": "textbox", "label": "Amount"}}}
    assert resolve_target("Amount", "fill", cat) is None  # two exact matches: never guess


def test_compile_scenario_and_unresolved():
    story = Story("s", "S", "", [])
    ok = Scenario("ok", [Step("Given", "I open the app"), Step("When", 'I fill "Amount" with "10"'),
                         Step("And", 'I click "Submit claim"'), Step("Then", '"Claim result" should contain "submitted"'),
                         Step("And", '"Claim result" should not contain "error"')])  # fmt: skip
    lines, used, problem = compile_scenario(story, ok, CATALOG)
    assert problem is None
    assert lines == ['    ui.goto("/")', "    ui.fill('amount_input', '10')", "    ui.click('submit_button')",
                     "    ui.expect_text('result_region', 'submitted')", "    ui.expect_no_text('result_region', 'error')"]  # fmt: skip
    free = Scenario("free", [Step("When", "I file a big claim")])
    assert "not in the step vocabulary" in compile_scenario(story, free, CATALOG)[2]
    res = generate_ui_tests([Story("s", "S", "", [], [ok, free])], CATALOG)
    assert len(res.tests) == 1 and len(res.unresolved) == 1
    assert set(res.locators) == {"amount_input", "submit_button", "result_region"}


FP_SUBMIT = {"role": "button", "type": "submit", "id": "submit-claim", "testid": "submit-claim", "text": "Submit claim",
             "classes": ["btn"], "section": "File a claim", "rank": 0, "role_count": 1}  # fmt: skip


def test_score_survives_redesign_but_not_role_change():
    redesigned = {**FP_SUBMIT, "id": "btn-file-claim", "testid": "file-claim", "text": "Submit Claim", "classes": ["cta"]}
    assert score(FP_SUBMIT, redesigned) > 0.8
    assert score(FP_SUBMIT, {**redesigned, "role": "link"}) == 0.0
    other = {"role": "button", "text": "Cancel", "section": "Other", "rank": 0, "role_count": 1}
    assert score(FP_SUBMIT, other) < 0.3


def test_decide_threshold_and_margin():
    a = {"role": "button", "text": "Save"}
    b = {"role": "button", "text": "Save"}
    ranked = rank_candidates({"role": "button", "text": "Save"}, [a, b])
    best, reason = decide(ranked, 0.6, 0.08)
    assert best is None and "ambiguous" in reason
    best, _ = decide(rank_candidates({"role": "button", "text": "Save"}, [a]), 0.6, 0.08)
    assert best is not None


def test_build_selector_priority_and_quoting():
    assert build_selector({"testid": "x", "id": "y"}) == '[data-testid="x"]'
    assert build_selector({"id": "y"}) == "#y"
    assert build_selector({"id": "1bad id", "role": "button", "text": 'Say "hi"'}) == 'role=button[name="Say \\"hi\\""]'
    assert build_selector({"testid": "x", "role": "button", "text": "Go"}, multiple=True) == 'role=button[name="Go"]'


def test_apply_heals_rules(tmp_path: Path):
    loc = tmp_path / "locators.json"
    loc.write_text(
        json.dumps({"a": {"selector": "#old", "fingerprint": {"id": "old"}}, "b": {"selector": "#b1"}, "c": {"selector": "#c1"}})
    )
    heals = [
        {"key": "a", "old_selector": "#old", "new_selector": "#new", "score": 0.9, "method": "fingerprint", "test_outcome": "passed", "at": "t", "new_fingerprint": {"id": "new"}},
        {"key": "a", "old_selector": "#old", "new_selector": "#new", "score": 0.9, "method": "reused", "test_outcome": "failed", "at": "t"},
        {"key": "b", "old_selector": "#b1", "new_selector": "#b2", "score": 0.9, "method": "fingerprint", "test_outcome": "failed", "at": "t"},
        {"key": "c", "old_selector": "#c1", "new_selector": None, "score": 0.2, "method": "failed", "test_outcome": "failed", "at": "t"},
    ]  # fmt: skip
    hp = tmp_path / "heals.json"
    hp.write_text(json.dumps(heals))
    applied = apply_heals(loc, hp)
    data = json.loads(loc.read_text())
    assert [a["key"] for a in applied] == ["a"]  # proven by a passing test
    assert data["a"]["selector"] == "#new" and data["a"]["history"][0]["selector"] == "#old"
    assert data["a"]["fingerprint"] == {"id": "new"}
    assert data["b"]["selector"] == "#b1"  # no passing test used it
    assert data["c"]["selector"] == "#c1"  # refused


# ---------------------------------------------------------------- real browser


@pytest.fixture(scope="module")
def page():
    pw = pytest.importorskip("playwright.sync_api")
    try:
        p = pw.sync_playwright().start()
        browser = p.chromium.launch()
    except Exception as exc:  # browser not installed
        pytest.skip(f"chromium not available: {exc}")
    pg = browser.new_page()
    yield pg
    browser.close()
    p.stop()


V1 = '<section aria-label="Pay"><label for="amt">Amount</label><input id="amt"><button id="go" data-testid="go">Pay now</button></section>'
V2 = '<section aria-label="Pay"><label for="x1">Amount (INR)</label><input id="x1"><button id="x2" class="cta">Pay Now</button></section>'


def _ui(page, locators, rec):
    return SmartUI(page, "http://unused", locators, rec, "t::1", threshold=0.62, margin=0.08)


def test_dom_scan_and_heal_in_browser(page):
    page.set_content(V1)
    els = {e["id"]: e for e in page.evaluate(DOM_JS)}
    assert els["go"]["role"] == "button" and els["go"]["section"] == "Pay" and els["amt"]["label"] == "Amount"
    from regenerix.healing import fingerprint

    locators = {"amount_input": {"selector": "#amt", "fingerprint": fingerprint(els["amt"])},
                "pay_button": {"selector": '[data-testid="go"]', "fingerprint": fingerprint(els["go"])}}  # fmt: skip
    page.set_content(V2)
    rec = HealRecorder()
    ui = _ui(page, locators, rec)
    ui.fill("amount_input", "500")
    assert page.input_value("#x1") == "500"
    assert ui.locate("pay_button").get_attribute("id") == "x2"
    assert {e.key: e.new_selector for e in rec.events} == {"amount_input": "#x1", "pay_button": "#x2"}


def test_heal_refuses_when_element_is_gone(page):
    page.set_content(V1)
    from regenerix.healing import fingerprint

    fp = fingerprint({e["id"]: e for e in page.evaluate(DOM_JS)}["go"])
    page.set_content('<section aria-label="Other"><a href="#">Help</a></section>')
    rec = HealRecorder()
    with pytest.raises(LocatorNotFound, match="healing refused"):
        _ui(page, {"pay_button": {"selector": "#go", "fingerprint": fp}}, rec).locate("pay_button")
    assert rec.events[0].method == "failed"
