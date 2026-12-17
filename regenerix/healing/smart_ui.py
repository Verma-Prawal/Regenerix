"""Run-time helper used by generated UI tests.

Tests refer to elements by logical key ("submit_claim_button"). Keys map to a primary
selector plus a fingerprint in locators.json. If the primary selector no longer matches,
SmartUI scores the live page against the fingerprint and continues with the best match,
recording the heal. Heals from passing tests can then be written back into locators.json
(`apply_heals`), which is how the suite repairs itself.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .fingerprint import DOM_JS, build_selector, decide, fingerprint, rank_candidates

PRIMARY_TIMEOUT_MS = 3000
EXPECT_TIMEOUT_MS = 5000

# Optional LLM tie-breaker: (fingerprint, top candidates) -> index or None
Chooser = Callable[[dict[str, Any], list[dict[str, Any]]], "int | None"]


class LocatorNotFound(AssertionError):
    """The element is gone and no candidate was a confident match. The test must fail."""


@dataclass
class HealEvent:
    test: str
    key: str
    old_selector: str
    new_selector: str | None
    score: float
    method: str  # fingerprint | llm | failed
    reason: str
    new_fingerprint: dict[str, Any] | None = None
    at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))


class HealRecorder:
    def __init__(self) -> None:
        self.events: list[HealEvent] = []
        self.outcomes: dict[str, str] = {}
        self.session_heals: dict[str, HealEvent] = {}  # key -> first successful heal, reused by later tests
        self._lock = threading.Lock()

    def add(self, ev: HealEvent) -> None:
        with self._lock:
            self.events.append(ev)
            if ev.new_selector and ev.method in ("fingerprint", "llm"):
                self.session_heals.setdefault(ev.key, ev)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = [{**asdict(e), "test_outcome": self.outcomes.get(e.test, "unknown")} for e in self.events]
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class SmartUI:
    def __init__(
        self,
        page,
        base_url: str,
        locators: dict[str, dict[str, Any]],
        recorder: HealRecorder,
        test_id: str,
        threshold: float = 0.62,
        margin: float = 0.08,
        chooser: Chooser | None = None,
        healing: bool = True,
    ):
        self.page = page
        self.base_url = base_url.rstrip("/")
        self.locators = locators
        self.recorder = recorder
        self.test_id = test_id
        self.threshold = threshold
        self.margin = margin
        self.chooser = chooser
        self.healing = healing
        self._healed: dict[str, str] = {}  # key -> selector, so one test heals a key once

    # ------------------------------------------------------------------ actions
    def goto(self, path: str = "/") -> None:
        self.page.goto(self.base_url + path)
        self.page.wait_for_load_state("networkidle")

    def fill(self, key: str, value: str) -> None:
        self.locate(key).fill(value)

    def select(self, key: str, value: str) -> None:
        loc = self.locate(key)
        try:
            loc.select_option(value, timeout=EXPECT_TIMEOUT_MS)
        except Exception:
            loc.select_option(label=value, timeout=EXPECT_TIMEOUT_MS)

    def click(self, key: str) -> None:
        self.locate(key).click()
        self.page.wait_for_load_state("networkidle")

    def expect_text(self, key: str, text: str) -> None:
        from playwright.sync_api import expect

        expect(self.locate(key)).to_contain_text(text, timeout=EXPECT_TIMEOUT_MS)

    def expect_no_text(self, key: str, text: str) -> None:
        from playwright.sync_api import expect

        expect(self.locate(key)).not_to_contain_text(text, timeout=EXPECT_TIMEOUT_MS)

    def expect_page_text(self, text: str) -> None:
        from playwright.sync_api import expect

        expect(self.page.locator("body")).to_contain_text(text, timeout=EXPECT_TIMEOUT_MS)

    # ------------------------------------------------------------------ resolution
    def _entry(self, key: str) -> dict[str, Any]:
        if key not in self.locators:
            raise KeyError(f"Unknown locator key {key!r}; known: {sorted(self.locators)[:10]}")
        return self.locators[key]

    def locate(self, key: str):
        entry = self._entry(key)
        if key not in self._healed and key in self.recorder.session_heals:
            # Another test already healed this key: reuse it (recorded, so acceptance still needs this test to pass).
            prior = self.recorder.session_heals[key]
            self._healed[key] = prior.new_selector
            self.recorder.add(
                HealEvent(
                    self.test_id,
                    key,
                    entry["selector"],
                    prior.new_selector,
                    prior.score,
                    "reused",
                    f"reused heal from {prior.test}",
                    prior.new_fingerprint,
                )
            )
        selector = self._healed.get(key, entry["selector"])
        loc = self.page.locator(selector)
        loc = loc.first if entry.get("multiple") else loc
        try:
            loc.first.wait_for(state="attached", timeout=PRIMARY_TIMEOUT_MS)
            return loc
        except Exception:
            if not self.healing:
                raise LocatorNotFound(f"{key}: selector {selector!r} matched nothing (healing disabled)") from None
        return self._heal(key, entry, selector)

    def _heal(self, key: str, entry: dict[str, Any], old_selector: str):
        candidates = self.page.evaluate(DOM_JS)
        ranked = rank_candidates(entry.get("fingerprint", {}), candidates)
        best, reason = decide(ranked, self.threshold, self.margin)
        method = "fingerprint"
        if best is None and self.chooser and ranked:
            top = [r.candidate for r in ranked[:5]]
            idx = self.chooser(entry.get("fingerprint", {}), top)
            if idx is not None and 0 <= idx < len(top):
                best, method, reason = ranked[idx], "llm", f"LLM chose candidate {idx} ({reason})"
        if best is None:
            self.recorder.add(
                HealEvent(self.test_id, key, old_selector, None, ranked[0].score if ranked else 0.0, "failed", reason)
            )
            hints = "; ".join(
                f"{r.candidate.get('role')} '{r.candidate.get('text') or r.candidate.get('label') or r.candidate.get('aria_label')}' ({r.score:.2f})"
                for r in ranked[:3]
            )
            raise LocatorNotFound(
                f"{key}: {old_selector!r} matched nothing and healing refused: {reason}. Closest: {hints or 'none'}"
            )

        new_selector = build_selector(best.candidate, multiple=bool(entry.get("multiple")))
        loc = self.page.locator(new_selector)
        count = loc.count()
        if count == 0 or (count > 1 and not entry.get("multiple")):
            self.recorder.add(
                HealEvent(
                    self.test_id,
                    key,
                    old_selector,
                    new_selector,
                    best.score,
                    "failed",
                    f"rebuilt selector matched {count} elements",
                )
            )
            raise LocatorNotFound(f"{key}: healed selector {new_selector!r} is not unique ({count} matches)")
        self._healed[key] = new_selector
        self.recorder.add(
            HealEvent(self.test_id, key, old_selector, new_selector, best.score, method, reason, fingerprint(best.candidate))
        )
        return loc.first if entry.get("multiple") else loc


def apply_heals(locators_path: Path, heals_path: Path) -> list[dict[str, Any]]:
    """Write accepted heals back into locators.json.

    A heal is accepted when at least one test that used it passed, no attempt to heal that key
    failed, and every test agreed on the same new selector (a test that failed for another
    reason does not veto a heal that other tests proved). The previous selector is kept in
    `history` for review and rollback.
    """
    locators = json.loads(locators_path.read_text(encoding="utf-8"))
    heals = json.loads(heals_path.read_text(encoding="utf-8")) if heals_path.exists() else []
    by_key: dict[str, list[dict[str, Any]]] = {}
    for h in heals:
        by_key.setdefault(h["key"], []).append(h)
    applied = []
    for key, events in by_key.items():
        ok = any(e["test_outcome"] == "passed" for e in events) and all(e["method"] != "failed" for e in events)
        selectors = {e["new_selector"] for e in events}
        if not ok or len(selectors) != 1 or key not in locators:
            continue
        e = events[0]
        entry = locators[key]
        entry.setdefault("history", []).append({"selector": entry["selector"], "replaced_at": e["at"]})
        entry["selector"] = e["new_selector"]
        entry["fingerprint"] = e.get("new_fingerprint") or entry.get("fingerprint", {})
        applied.append({"key": key, "old": e["old_selector"], "new": e["new_selector"], "score": e["score"]})
    if applied:
        locators_path.write_text(json.dumps(locators, indent=2, ensure_ascii=False), encoding="utf-8")
    return applied
