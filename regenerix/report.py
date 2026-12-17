"""Report: generated suite vs hand-written suite, defects found, mutants, heals."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from . import __version__
from .evaluate import summarize_mutation


def _suite_block(tests: int, api: int, ui: int, run, cov, mutation) -> dict[str, Any]:
    m = summarize_mutation(mutation) if mutation else None
    return {
        "tests": tests,
        "api_tests": api,
        "ui_tests": ui,
        "passed": run.passed if run else None,
        "failed": (run.failed + run.errors) if run else None,
        "duration_s": run.duration_s if run else None,
        "line_coverage": cov.line_pct if cov else None,
        "branch_coverage": cov.branch_pct if cov else None,
        "coverage_by_file": cov.files if cov else {},
        "mutation_score": m["score"] if m else None,
        "mutation": m,
    }


def build_report(c) -> dict[str, Any]:
    active = [t for t in c.tests if t.status != "quarantined"]
    by_origin: dict[str, int] = {}
    for t in active:
        by_origin[t.origin] = by_origin.get(t.origin, 0) + 1
    gen = _suite_block(len(active), sum(t.kind == "api" for t in active), sum(t.kind == "ui" for t in active),
                       c.generated_run, c.generated_cov, c.mutation.get("generated"))  # fmt: skip
    gen["by_origin"] = by_origin
    suites = {"generated": gen}
    if c.hand_run is not None:
        api = sum(1 for t in c.hand_run.tests if "test_api" in t.file)
        suites["handwritten"] = _suite_block(
            len(c.hand_run.tests), api, len(c.hand_run.tests) - api, c.hand_run, c.hand_cov, c.mutation.get("handwritten")
        )

    mutants = []
    only_gen = only_hand = 0
    for i, m in enumerate(c.mutants):
        row = asdict(m)
        row.pop("context", None)
        for name, results in c.mutation.items():
            row[name] = results[i].status
            row[f"{name}_killed_by"] = results[i].killed_by
        g, h = row.get("generated"), row.get("handwritten")
        if g and h:
            only_gen += g != "survived" and h == "survived"
            only_hand += h != "survived" and g == "survived"
        mutants.append(row)

    return {
        "tool": f"regenerix {__version__}",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "project": c.project.name,
        "spec": {"title": c.spec.title, "version": c.spec.version, "operations": len(c.spec.operations)},
        "stories": [{"slug": s.slug, "title": s.title, "scenarios": len(s.scenarios)} for s in c.stories],
        "provider": c.llm.name if c.llm else "rules",
        "suites": suites,
        "defects": c.defects,
        "unresolved_scenarios": c.unresolved,
        "triage": c.triage_log,
        "mutation": {"mutants": mutants, "only_generated_kills": only_gen, "only_handwritten_kills": only_hand},
        "strengthen": c.strengthen_log,
        "locators": {k: {"selector": v["selector"], "role": v.get("role"), "name": v.get("name")} for k, v in c.locators.items()},
        "tests": [{**t.to_dict(), "file": f"test_{t.kind}_{t.group}.py"} for t in c.tests],
        "llm_usage": c.meter.to_dict(),
        "timings_s": c.timings,
        "heal_runs": [],
    }


def _v(x: Any, suffix: str = "") -> str:
    return "n/a" if x is None else f"{x}{suffix}"


def to_markdown(r: dict[str, Any]) -> str:
    g = r["suites"]["generated"]
    h = r["suites"].get("handwritten")
    lines = [
        f"# Regenerix report: {r['project']}",
        "",
        f"Spec: {r['spec']['title']} {r['spec']['version']} ({r['spec']['operations']} operations) · provider: {r['provider']} · {r['generated_at']}",
        "",
        "## Generated vs hand-written",
        "",
        "| Metric | Generated | Hand-written |",
        "|---|---|---|",
    ]
    rows = [
        (
            "Tests (API / UI)",
            f"{g['tests']} ({g['api_tests']} / {g['ui_tests']})",
            f"{h['tests']} ({h['api_tests']} / {h['ui_tests']})" if h else "n/a",
        ),
        ("Passing on the unchanged app", f"{_v(g['passed'])}/{g['tests']}", f"{_v(h['passed'])}/{h['tests']}" if h else "n/a"),
        ("Line coverage", _v(g["line_coverage"], "%"), _v(h["line_coverage"], "%") if h else "n/a"),
        ("Branch coverage", _v(g["branch_coverage"], "%"), _v(h["branch_coverage"], "%") if h else "n/a"),
        ("Mutation score (API tests)", _v(g["mutation_score"], "%"), _v(h["mutation_score"], "%") if h else "n/a"),
    ]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    m = r["mutation"]
    if m["mutants"]:
        lines += [
            "",
            f"Mutants killed only by the generated suite: **{m['only_generated_kills']}** · only by the hand-written suite: **{m['only_handwritten_kills']}**",
        ]
    lines += ["", "## Suspected defects", ""]
    if r["defects"]:
        lines += [f"- **{d['title']}** ({d['verdict']}): {d['evidence']}" for d in r["defects"]]
    else:
        lines.append("None.")
    if r["unresolved_scenarios"]:
        lines += ["", "## Scenarios not automated", ""] + [f"- {u['ref']}: {u['reason']}" for u in r["unresolved_scenarios"]]
    surv = [x for x in m["mutants"] if x.get("generated") == "survived"]
    lines += ["", f"## Surviving mutants ({len(surv)})", ""]
    lines += [
        f"- `{x['id']}` {x['file']}:{x['line']} {x['description']}: `{x['original']}` → `{x['mutated']}`" for x in surv[:40]
    ] or ["None."]
    if r["strengthen"]:
        s = r["strengthen"]
        lines += [
            "",
            f"LLM mutation hardening: {s.get('kept', 0)}/{s.get('proposed', 0)} proposed tests kept, {s.get('newly_killed', 0)} more mutants killed.",
        ]
    for hr in r.get("heal_runs", []):
        lines += ["", f"## Self-healing run on UI {hr['ui_version']}", "",
                  f"Generated UI tests: {hr['healing_on']['passed']}/{hr['healing_on']['total']} passed with healing, "
                  f"{hr['healing_off']['passed']}/{hr['healing_off']['total']} without; hand-written UI tests: "
                  f"{_v(hr.get('handwritten', {}).get('passed'))}/{_v(hr.get('handwritten', {}).get('total'))}.", ""]  # fmt: skip
        lines += [
            f"- `{e['key']}`: `{e['old_selector']}` → `{e['new_selector'] or 'refused'}` ({e['score']:.2f}, {e['method']}{'; accepted' if e.get('accepted') else ''})"
            for e in hr["heals"]
        ]
    lines += [
        "",
        f"LLM usage: {r['llm_usage']['calls']} calls, {r['llm_usage']['input_tokens'] + r['llm_usage']['output_tokens']} tokens.",
        "",
    ]
    return "\n".join(lines)
