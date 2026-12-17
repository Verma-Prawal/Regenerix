"""Explores the running UI and builds the locator catalogue (logical key -> selector + fingerprint).

Before scanning, the app is seeded through its own API (the first successful create example of
each POST operation), so that list rows and their action buttons exist and can be catalogued.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from .healing.fingerprint import DOM_JS, build_selector, fingerprint
from .spec import Spec

_ROLE_SUFFIX = {
    "button": "button",
    "link": "link",
    "textbox": "input",
    "combobox": "select",
    "status": "region",
    "table": "table",
    "checkbox": "checkbox",
}


def seed_via_api(spec: Spec, base_url: str, api_key: str | None) -> list[str]:
    seeded = []
    with httpx.Client(base_url=base_url, timeout=10) as client:
        if spec.reset_op:
            client.request(spec.reset_op.method, spec.reset_op.path)
        for op in spec.operations:
            if op.method != "POST" or op.is_reset or not op.body_examples:
                continue
            for name, body in op.body_examples.items():
                exp = op.expected_for(name)
                if exp and 200 <= exp[0] < 300 and "{" not in op.path:
                    headers = {spec.api_key_header: api_key} if op.secured and spec.api_key_header and api_key else {}
                    r = client.request(op.method, op.path, json=body, headers=headers)
                    if r.status_code < 300:
                        seeded.append(f"{op.operation_id}:{name}")
                    break
    return seeded


def scan_page(base_url: str, path: str = "/") -> list[dict[str, Any]]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(base_url.rstrip("/") + path)
            page.wait_for_load_state("networkidle")
            return page.evaluate(DOM_JS)
        finally:
            browser.close()


def element_name(el: dict[str, Any]) -> str:
    return (
        el.get("text")
        or el.get("label")
        or el.get("aria_label")
        or el.get("placeholder")
        or el.get("id")
        or el.get("testid")
        or el.get("tag", "")
    )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "element"


def build_catalog(elements: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One entry per distinct element; repeated elements (e.g. a button on every row) become one `multiple` entry."""
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for el in elements:
        if not el.get("role"):
            continue  # landmarks/sections are context for fingerprints, not test targets
        groups.setdefault((el.get("section", ""), el.get("role", ""), element_name(el)), []).append(el)

    catalog: dict[str, dict[str, Any]] = {}
    for (section, role, name), els in groups.items():
        el = els[0]
        # Without a stable id/test id the element is probably repeated (one per row): act on the first match.
        multiple = len(els) > 1 or not (el.get("id") or el.get("testid"))
        suffix = _ROLE_SUFFIX.get(role, role or "element")
        key = _slug(name) if _slug(name).endswith(suffix) else f"{_slug(name)}_{suffix}"
        if key in catalog:
            key = f"{_slug(section)}_{key}"
        selector = build_selector(el, multiple=multiple)
        catalog[key] = {
            "selector": selector,
            "multiple": multiple,
            "role": role,
            "name": name,
            "section": section,
            "fingerprint": fingerprint(el),
        }
    return catalog
