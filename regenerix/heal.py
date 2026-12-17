"""Self-healing run: execute a generated suite against a changed UI.

Runs the UI tests three ways on the new UI version so the effect of healing is measurable:
  1. generated suite with healing OFF (what a normal locator-based suite would do)
  2. generated suite with healing ON
  3. the hand-written UI tests (for contrast)
With accept=True, heals proven by passing tests are written back into locators.json.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from .config import Settings
from .evaluate import generated_kind, handwritten_kind
from .healing import apply_heals
from .project import load_project
from .report import to_markdown
from .runner import RunResult, run_pytest, serve


def _counts(r: RunResult) -> dict:
    return {"passed": r.passed, "total": r.total, "failed_tests": [t.name for t in r.failing()]}


def run_heal(project_path: Path, run_dir: Path, ui_version: str, accept: bool, settings: Settings,
             emit: Callable[[str, str, str], None] | None = None, compare: bool = True) -> dict:  # fmt: skip
    emit = emit or (lambda s, lvl, m: print(f"[{lvl}] {s}: {m}", flush=True))
    project = load_project(project_path)
    suite = run_dir / "suite"
    if not (suite / "locators.json").exists():
        raise ValueError("This run has no generated UI tests to heal.")
    work = run_dir / "work" / f"heal-{ui_version}"
    work.mkdir(parents=True, exist_ok=True)
    heals_path = work / "heals.json"
    heals_path.unlink(missing_ok=True)

    result: dict = {"ui_version": ui_version}
    with serve(project, ui_version=ui_version) as base_url:
        if compare:
            emit("heal", "info", f"UI {ui_version}: running generated UI tests with healing OFF ...")
            off = run_pytest(suite, generated_kind(project, suite, work / "heals-off.json", healing=False).env_for(base_url, False),
                             work / "junit-off.xml", "ui", timeout=settings.test_timeout_s)  # fmt: skip
            result["healing_off"] = _counts(off)
            hw = handwritten_kind(project)
            if hw is not None:
                emit("heal", "info", f"UI {ui_version}: running hand-written UI tests ...")
                hand = run_pytest(
                    hw.suite_dir, hw.env_for(base_url, False), work / "junit-hand.xml", "ui", timeout=settings.test_timeout_s
                )
                result["handwritten"] = _counts(hand)
        emit("heal", "info", f"UI {ui_version}: running generated UI tests with healing ON ...")
        on = run_pytest(suite, generated_kind(project, suite, heals_path, healing=True).env_for(base_url, False),
                        work / "junit-on.xml", "ui", timeout=settings.test_timeout_s)  # fmt: skip
        result["healing_on"] = _counts(on)
    result.setdefault("healing_off", {"passed": None, "total": None, "failed_tests": []})

    events = json.loads(heals_path.read_text(encoding="utf-8")) if heals_path.exists() else []
    keys: dict[str, dict] = {}
    for e in events:
        k = keys.setdefault(e["key"], {"key": e["key"], "old_selector": e["old_selector"], "new_selector": None, "score": e["score"],
                                       "method": e["method"], "reason": e["reason"], "tests_passed": 0, "tests_failed": 0})  # fmt: skip
        if e["method"] in ("fingerprint", "llm"):
            k.update(new_selector=e["new_selector"], score=e["score"], method=e["method"], reason=e["reason"])
        if e["test_outcome"] == "passed":
            k["tests_passed"] += 1
        else:
            k["tests_failed"] += 1
    applied = apply_heals(suite / "locators.json", heals_path) if accept else []
    accepted = {a["key"] for a in applied}
    for k in keys.values():
        k["accepted"] = k["key"] in accepted
    result["heals"] = sorted(keys.values(), key=lambda k: (k["new_selector"] is None, k["key"]))
    result["accepted"] = len(applied)
    healed = sum(1 for k in keys.values() if k["new_selector"])
    emit("heal", "info", f"Healed {healed} locator(s), refused {len(keys) - healed}; generated UI tests {on.passed}/{on.total} passed"
         + (f" (without healing {result['healing_off']['passed']}/{result['healing_off']['total']})" if compare else "")
         + (f"; {len(applied)} heal(s) written to locators.json" if accept else ""))  # fmt: skip

    report_path = run_dir / "report.json"
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report.setdefault("heal_runs", []).append(result)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        (run_dir / "report.md").write_text(to_markdown(report), encoding="utf-8")
    return result
