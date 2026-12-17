"""Element fingerprints, selector building and candidate scoring for locator healing.

A fingerprint is everything we knew about an element when the test was generated
(test id, id, text, label, section, structural rank, ...). When the primary selector
stops matching, every element on the page is scored against the fingerprint.
A heal is accepted only if the best score clears a threshold AND beats the runner-up
by a margin, so an ambiguous page fails the test instead of clicking the wrong thing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

DOM_JS = (Path(__file__).parent / "dom.js").read_text(encoding="utf-8")

FINGERPRINT_KEYS = (
    "tag", "role", "type", "id", "testid", "name", "text", "label",
    "aria_label", "placeholder", "classes", "section", "rank", "role_count",
)  # fmt: skip

# Weights reflect how stable each signal tends to be across UI redesigns.
WEIGHTS = {
    "testid": 0.20,
    "id": 0.15,
    "text": 0.22,
    "label": 0.22,
    "aria_label": 0.20,
    "placeholder": 0.06,
    "name": 0.10,
    "section": 0.15,
    "classes": 0.04,
    "type": 0.04,
    "rank": 0.06,
}
UNIQUE_IN_SECTION_BONUS = 0.20


def fingerprint(element: dict[str, Any]) -> dict[str, Any]:
    return {k: element.get(k) for k in FINGERPRINT_KEYS if element.get(k) not in (None, "", [])}


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", _norm(s)) if t}


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


@lru_cache(maxsize=4096)
def text_similarity(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return max(SequenceMatcher(None, a, b).ratio(), _jaccard(_tokens(a), _tokens(b)))


def _attr_similarity(key: str, old: Any, new: Any) -> float:
    if key in ("id", "testid", "name"):
        if _norm(old) == _norm(new):
            return 1.0
        return _jaccard(_tokens(old), _tokens(new))  # renamed ids share words or nothing; ratios are noise
    if key == "classes":
        return _jaccard(set(old or []), set(new or []))
    if key == "type":
        return 1.0 if _norm(old) == _norm(new) else 0.0
    if key == "section":
        return 1.0 if _norm(old) == _norm(new) else _jaccard(_tokens(old), _tokens(new))
    return text_similarity(str(old), str(new))


def score(fp: dict[str, Any], cand: dict[str, Any]) -> float:
    """0..1 similarity between a stored fingerprint and a live candidate. Role must match."""
    if (fp.get("role") or "") != (cand.get("role") or ""):
        return 0.0
    total = gained = 0.0
    same_section = _norm(fp.get("section")) == _norm(cand.get("section")) and bool(fp.get("section"))
    for key, w in WEIGHTS.items():
        if key == "rank":
            if "rank" in fp and same_section:
                total += w
                gained += w if fp.get("rank") == cand.get("rank") else 0.0
            continue
        old = fp.get(key)
        if old in (None, "", []):
            continue  # we never knew this attribute, so it says nothing
        total += w
        gained += w * _attr_similarity(key, old, cand.get(key))
    s = gained / total if total else 0.0
    if same_section and fp.get("role_count") == 1 and cand.get("role_count") == 1:
        s += UNIQUE_IN_SECTION_BONUS  # the only button in "Policy lookup" is still the only button there
    return round(min(s, 1.0), 4)


@dataclass
class Ranked:
    candidate: dict[str, Any]
    score: float


def rank_candidates(fp: dict[str, Any], candidates: list[dict[str, Any]]) -> list[Ranked]:
    ranked = [Ranked(c, score(fp, c)) for c in candidates]
    ranked = [r for r in ranked if r.score > 0]
    ranked.sort(key=lambda r: r.score, reverse=True)
    return ranked


def decide(ranked: list[Ranked], threshold: float, margin: float) -> tuple[Ranked | None, str]:
    if not ranked:
        return None, "no candidate with the same role"
    best = ranked[0]
    runner_up = ranked[1].score if len(ranked) > 1 else 0.0
    if best.score < threshold:
        return None, f"best match scored {best.score:.2f} (< {threshold:.2f})"
    if best.score - runner_up < margin:
        return None, f"ambiguous: {best.score:.2f} vs {runner_up:.2f}"
    return best, f"score {best.score:.2f}, next {runner_up:.2f}"


def _q(value: str) -> str:
    return json.dumps(value)  # double-quoted, escaped: safe inside Playwright selectors


def build_selector(el: dict[str, Any], multiple: bool = False) -> str:
    """Most stable selector first: test id, then id, then role + accessible name."""
    if el.get("testid") and not multiple:
        return f"[data-testid={_q(el['testid'])}]"
    if el.get("id") and not multiple and re.fullmatch(r"[A-Za-z][\w-]*", el["id"]):
        return f"#{el['id']}"
    name = el.get("text") or el.get("label") or el.get("aria_label") or el.get("placeholder")
    if el.get("role") and name:
        return f"role={el['role']}[name={_q(name)}]"
    if el.get("name"):
        return f"{el.get('tag', '*')}[name={_q(el['name'])}]"
    return el.get("tag", "*")
