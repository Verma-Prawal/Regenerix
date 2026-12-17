"""The agent pipeline (LangGraph).

load -> explore -> generate -> validate -> execute -> triage --(repaired, budget left)--> execute
                                                             \\-> evaluate -> strengthen -> report
                                                                          \\-------------> report
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import __version__
from .config import Settings
from .evaluate import generated_kind, handwritten_kind, mutation_test, run_with_coverage, summarize_mutation
from .explorer import build_catalog, scan_page, seed_via_api
from .gen_api import generate_api_tests
from .gen_ui import generate_ui_tests
from .llm import UsageMeter, make_llm
from .llm import tasks as llm_tasks
from .llm.base import LLMClient, LLMResponse
from .models import GeneratedTest
from .mutation import generate_mutants, to_dicts
from .project import Project, load_project
from .render import write_suite
from .runner import RunResult, run_pytest, serve
from .spec import load_spec
from .stories import load_stories
from .validate import CodeRejected, check_test_code, to_generated

Emit = Callable[[str, str, str], None]


@dataclass
class RunOptions:
    provider: str = "rules"
    include_ui: bool = True
    mutation: bool = True
    strengthen: bool = True
    max_repairs: int = 2
    compare_handwritten: bool = True


class Metered:
    """Wraps an LLM so every call is counted against the agent that made it."""

    def __init__(self, llm: LLMClient, meter: UsageMeter):
        self.llm, self.meter, self.agent = llm, meter, "unknown"
        self.name = llm.name

    def complete(self, system: str, prompt: str, *, max_tokens: int = 8000) -> LLMResponse:
        resp = self.llm.complete(system, prompt, max_tokens=max_tokens)
        self.meter.record(self.agent, resp)
        return resp


class State(TypedDict, total=False):
    attempts: int
    repaired: bool


@dataclass
class Context:
    project: Project
    run_dir: Path
    options: RunOptions
    settings: Settings
    emit: Emit
    llm: Metered | None
    meter: UsageMeter
    spec: Any = None
    stories: list = field(default_factory=list)
    catalog: dict = field(default_factory=dict)
    tests: list[GeneratedTest] = field(default_factory=list)
    locators: dict = field(default_factory=dict)
    unresolved: list = field(default_factory=list)
    generated_run: RunResult | None = None
    generated_cov: Any = None
    hand_run: RunResult | None = None
    hand_cov: Any = None
    defects: list[dict] = field(default_factory=list)
    triage_log: list[dict] = field(default_factory=list)
    mutants: list = field(default_factory=list)
    mutant_sources: dict = field(default_factory=dict)
    mutation: dict[str, list] = field(default_factory=dict)
    strengthen_log: dict = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def suite_dir(self) -> Path:
        return self.run_dir / "suite"

    @property
    def work(self) -> Path:
        return self.run_dir / "work"

    def use(self, agent: str) -> Metered:
        assert self.llm is not None
        self.llm.agent = agent
        return self.llm

    def write_suite(self) -> None:
        meta = {"generator": f"regenerix {__version__}", "project": self.project.name, "spec": self.project.spec_path.name,
                "provider": self.options.provider, "prompt_version": llm_tasks.PROMPT_VERSION}  # fmt: skip
        write_suite(self.suite_dir, self.tests, self.locators, meta)


class Pipeline:
    def __init__(self, ctx: Context):
        self.c = ctx

    def _timed(self, name: str, fn):
        def wrapped(state: State) -> State:
            t = time.monotonic()
            out = fn(state)
            self.c.timings[name] = round(self.c.timings.get(name, 0) + time.monotonic() - t, 1)
            return out or {}

        return wrapped

    # ------------------------------------------------------------------ nodes
    def load(self, state: State) -> State:
        c = self.c
        c.spec = load_spec(c.project.spec_path)
        c.stories = load_stories(c.project.stories_dir) if c.project.stories_dir and c.project.stories_dir.exists() else []
        n_sc = sum(len(s.scenarios) for s in c.stories)
        c.emit(
            "load",
            "info",
            f"{c.spec.title} {c.spec.version}: {len(c.spec.operations)} operations; {len(c.stories)} stories, {n_sc} scenarios.",
        )
        return {}

    def explore(self, state: State) -> State:
        c = self.c
        if not c.options.include_ui or not c.stories:
            c.emit("explore", "info", "UI exploration skipped.")
            return {}
        with serve(c.project) as base_url:
            seeded = seed_via_api(c.spec, base_url, c.project.api_key)
            elements = scan_page(base_url)
        c.catalog = build_catalog(elements)
        (c.run_dir / "inventory.json").write_text(json.dumps(elements, indent=2, ensure_ascii=False), encoding="utf-8")
        c.emit(
            "explore",
            "info",
            f"Seeded {len(seeded)} record(s) via the API; catalogued {len(c.catalog)} targetable elements from {len(elements)} on the page.",
        )
        return {}

    def generate(self, state: State) -> State:
        c = self.c
        api_tests = generate_api_tests(c.spec)
        origins: dict[str, int] = {}
        for t in api_tests:
            origins[t.origin] = origins.get(t.origin, 0) + 1
        c.emit(
            "generate",
            "info",
            f"{len(api_tests)} API tests from the spec: " + ", ".join(f"{k}={v}" for k, v in sorted(origins.items())),
        )
        c.tests = list(api_tests)
        if c.catalog:
            ui = generate_ui_tests(c.stories, c.catalog)
            c.tests += ui.tests
            c.locators = ui.locators
            c.unresolved = [asdict(u) for u in ui.unresolved]
            c.emit(
                "generate",
                "info",
                f"{len(ui.tests)} UI tests compiled from Gherkin; {len(ui.unresolved)} scenario(s) need the LLM.",
            )
        if c.llm is not None:
            self._llm_generate()
        elif c.unresolved:
            c.emit(
                "generate",
                "warn",
                f"Rules mode: {len(c.unresolved)} free-form scenario(s) left unautomated: "
                + "; ".join(u["ref"] for u in c.unresolved),
            )
        c.write_suite()
        return {}

    def _llm_generate(self) -> None:
        c = self.c
        known = {t.name for t in c.tests}
        if c.unresolved:
            for story in c.stories:
                refs = {u["ref"] for u in c.unresolved}
                pending = [sc for sc in story.scenarios if f"{story.slug}#{_slug(sc.name)}" in refs]
                if not pending:
                    continue
                new, err = llm_tasks.write_story_tests(c.use("story_writer"), story, pending, c.catalog, known)
                for t in new:
                    known.add(t.name)
                c.tests += new
                used = {k for t in new for k in c.catalog if f"'{k}'" in t.code or f'"{k}"' in t.code}
                c.locators.update({k: c.catalog[k] for k in used})
                c.emit(
                    "generate",
                    "warn" if err else "info",
                    f"LLM wrote {len(new)} UI test(s) for '{story.slug}'" + (f" ({err})" if err else ""),
                )
            c.unresolved = []
        titles = [t.title for t in c.tests if t.kind == "api"]
        new, err = llm_tasks.write_rule_tests(c.use("rule_writer"), c.spec, c.stories, titles, known)
        c.tests += new
        c.emit(
            "generate",
            "warn" if err else "info",
            f"LLM wrote {len(new)} business-rule API test(s)" + (f" ({err})" if err else ""),
        )

    def validate(self, state: State) -> State:
        c = self.c
        env = generated_kind(c.project, c.suite_dir).env_for(None, True)
        proc = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
                              cwd=c.suite_dir, env=env, capture_output=True, text=True, timeout=120)  # fmt: skip  # noqa: S603
        broken = sorted(set(re.findall(r"ERROR collecting (\S+\.py)", proc.stdout)))
        if broken:
            for t in c.tests:
                if t.origin.startswith("llm") and any(b.endswith(f"test_{t.kind}_{t.group}.py") for b in broken):
                    t.status = "quarantined"
            c.write_suite()
            c.emit("validate", "warn", f"Quarantined LLM tests in files that failed to collect: {broken}")
        n = sum(1 for t in c.tests if t.status != "quarantined")
        c.emit("validate", "info", f"Suite collects cleanly: {n} tests in {len(list(c.suite_dir.glob('test_*.py')))} files.")
        return {}

    def execute(self, state: State) -> State:
        c = self.c
        c.emit(
            "execute",
            "info",
            "Running the generated suite on the unchanged app (API in-process, UI in Chromium) with coverage ...",
        )
        res, cov = run_with_coverage(c.project, generated_kind(c.project, c.suite_dir, c.work / "heals-baseline.json"), c.work / "generated",
                                     c.settings.test_timeout_s, ui=c.options.include_ui and bool(c.locators))  # fmt: skip
        c.generated_run, c.generated_cov = res, cov
        outcome = {t.name: t.outcome for t in res.tests}
        for t in c.tests:
            if t.status != "quarantined":
                t.status = outcome.get(t.name, t.status)
        c.emit("execute", "info" if not res.failing() else "warn",
               f"{res.passed} passed, {res.failed + res.errors} failed in {res.duration_s}s · coverage {cov.line_pct}% lines, {cov.branch_pct}% branches.")  # fmt: skip
        return {}

    def triage(self, state: State) -> State:
        c = self.c
        repaired = False
        by_name = {t.name: t for t in c.tests}
        c.defects = []
        for fail in c.generated_run.failing() if c.generated_run else []:
            t = by_name.get(fail.name)
            if t is None:
                continue
            evidence = _evidence(fail.message)
            if t.origin.startswith("spec-"):
                # The spec is the source of truth: a deterministic spec test failing means the app disagrees with the spec.
                t.status = "defect"
                c.defects.append(
                    {
                        "test": t.name,
                        "title": t.title,
                        "origin": t.origin,
                        "ref": t.source_ref,
                        "verdict": "spec violation",
                        "evidence": evidence,
                    }
                )
                continue
            if c.llm is None:
                t.status = "needs_review"
                c.defects.append(
                    {
                        "test": t.name,
                        "title": t.title,
                        "origin": t.origin,
                        "ref": t.source_ref,
                        "verdict": "needs review",
                        "evidence": evidence,
                    }
                )
                continue
            verdict = llm_tasks.triage_failure(c.use("triage"), c.spec, t, fail.message)
            c.triage_log.append({"test": t.name, **{k: v for k, v in verdict.items() if k != "fixed_code"}})
            if verdict["verdict"] == "app_defect":
                t.status = "defect"
                c.defects.append(
                    {
                        "test": t.name,
                        "title": t.title,
                        "origin": t.origin,
                        "ref": t.source_ref,
                        "verdict": "app defect (LLM triage)",
                        "evidence": verdict["reason"] or evidence,
                    }
                )
            elif (
                verdict["verdict"] == "test_error"
                and verdict.get("fixed_code")
                and state.get("attempts", 0) < c.options.max_repairs
            ):
                try:
                    parsed = check_test_code(verdict["fixed_code"], set(c.catalog) if t.kind == "ui" else None, None)
                    fixed = [p for p in parsed if p.name == t.name]
                    if not fixed:
                        raise CodeRejected("fixed code does not define the same test")
                    t.code = to_generated(fixed, t.kind, t.origin, t.group, t.source_ref)[0].code
                    t.status = "repaired"
                    repaired = True
                except CodeRejected as exc:
                    t.status = "quarantined"
                    c.emit("triage", "warn", f"{t.name}: repair rejected ({exc}); quarantined")
            else:
                t.status = "quarantined"
        if repaired:
            c.write_suite()
        q = sum(t.status == "quarantined" for t in c.tests)
        c.emit("triage", "info" if not c.defects else "warn",
               f"{len(c.defects)} suspected defect(s), {sum(t.status == 'repaired' for t in c.tests)} test(s) repaired, {q} quarantined.")  # fmt: skip
        if q:
            c.write_suite()
        return {"attempts": state.get("attempts", 0) + (1 if repaired else 0), "repaired": repaired}

    def route_after_triage(self, state: State) -> str:
        return "execute" if state.get("repaired") and state.get("attempts", 0) <= self.c.options.max_repairs else "evaluate"

    def evaluate(self, state: State) -> State:
        c = self.c
        hw = handwritten_kind(c.project) if c.options.compare_handwritten else None
        if hw is not None:
            c.emit("evaluate", "info", "Running the hand-written suite for comparison ...")
            c.hand_run, c.hand_cov = run_with_coverage(
                c.project, hw, c.work / "handwritten", c.settings.test_timeout_s, ui=c.options.include_ui
            )
            c.emit(
                "evaluate",
                "info",
                f"Hand-written: {c.hand_run.passed} passed, {c.hand_run.failed + c.hand_run.errors} failed · coverage {c.hand_cov.line_pct}% lines, {c.hand_cov.branch_pct}% branches.",
            )
        if not c.options.mutation or not c.project.mutation_package:
            return {}
        c.mutants, c.mutant_sources = generate_mutants(
            c.project.pythonpath,
            [(t.file, t.operators) for t in c.project.mutation_targets],
            set(c.project.mutation_exclude_functions),
        )
        suites = [("generated", generated_kind(c.project, c.suite_dir), c.generated_run)]
        if hw is not None:
            suites.append(("handwritten", hw, c.hand_run))
        for name, kind, run in suites:
            failing = [
                f"{t.file}::{t.name}"
                for t in (run.failing() if run else [])
                if t.file.startswith("test_api") or "test_ui" not in t.file
            ]
            c.emit("evaluate", "info", f"Mutation testing the {name} suite against {len(c.mutants)} mutants ...")
            c.mutation[name] = mutation_test(
                c.project, kind, failing, c.mutants, c.mutant_sources, c.settings.mutant_timeout_s, c.settings.mutation_workers
            )
            c.emit("evaluate", "info", f"{name}: mutation score {summarize_mutation(c.mutation[name])['score']}%")
        return {}

    def route_after_evaluate(self, state: State) -> str:
        c = self.c
        if c.llm is not None and c.options.strengthen and c.mutation.get("generated"):
            if any(r.status == "survived" for r in c.mutation["generated"]):
                return "strengthen"
        return "report"

    def strengthen(self, state: State) -> State:
        c = self.c
        survivors_idx = [i for i, r in enumerate(c.mutation["generated"]) if r.status == "survived"]
        survivors = [asdict(c.mutants[i]) for i in survivors_idx]
        known = {t.name for t in c.tests}
        c.emit("strengthen", "info", f"Asking the LLM for tests that kill {len(survivors)} surviving mutants ...")
        new, err = llm_tasks.kill_mutants(c.use("mutant_killer"), c.spec, survivors, known)
        if err:
            c.emit("strengthen", "warn", err)
        if not new:
            c.strengthen_log = {"proposed": 0, "kept": 0, "newly_killed": 0}
            return {}
        # A new test must pass on the real code; otherwise it encodes wrong behaviour and is dropped.
        c.tests += new
        c.write_suite()
        env = generated_kind(c.project, c.suite_dir).env_for(None, True)
        check = run_pytest(
            c.suite_dir,
            env,
            c.work / "junit-strengthen.xml",
            "api",
            extra=["test_api_mutation_hardening.py"],
            timeout=c.settings.test_timeout_s,
        )
        ok = {t.name for t in check.tests if t.outcome == "passed"}
        for t in new:
            t.status = "passed" if t.name in ok else "quarantined"
        c.write_suite()
        kept = [t for t in new if t.status == "passed"]
        if kept:
            subset = [c.mutants[i] for i in survivors_idx]
            failing = [
                f"{t.file}::{t.name}" for t in (c.generated_run.failing() if c.generated_run else []) if "test_ui" not in t.file
            ]
            rerun = mutation_test(
                c.project,
                generated_kind(c.project, c.suite_dir),
                failing,
                subset,
                c.mutant_sources,
                c.settings.mutant_timeout_s,
                c.settings.mutation_workers,
            )
            for i, r in zip(survivors_idx, rerun, strict=True):
                c.mutation["generated"][i] = r
            killed = sum(r.status != "survived" for r in rerun)
        else:
            killed = 0
        c.strengthen_log = {"proposed": len(new), "kept": len(kept), "newly_killed": killed}
        c.emit("strengthen", "info", f"Kept {len(kept)}/{len(new)} new tests (the rest failed on the real code); they killed {killed} more mutants. "
               f"Mutation score now {summarize_mutation(c.mutation['generated'])['score']}%.")  # fmt: skip
        # Refresh results and coverage so the report reflects the final suite.
        res, cov = run_with_coverage(c.project, generated_kind(c.project, c.suite_dir), c.work / "generated-final", c.settings.test_timeout_s,
                                     ui=c.options.include_ui and bool(c.locators))  # fmt: skip
        c.generated_run, c.generated_cov = res, cov
        return {}

    def report(self, state: State) -> State:
        from .report import build_report

        report = build_report(self.c)
        (self.c.run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        from .report import to_markdown

        (self.c.run_dir / "report.md").write_text(to_markdown(report), encoding="utf-8")
        g = report["suites"]["generated"]
        self.c.emit("report", "info", f"Done. Generated suite: {g['tests']} tests, mutation score {g['mutation_score']}%, "
                    f"line coverage {g['line_coverage']}%. {len(report['defects'])} suspected defect(s).")  # fmt: skip
        return {}

    def graph(self):
        g = StateGraph(State)
        for name in ("load", "explore", "generate", "validate", "execute", "triage", "evaluate", "strengthen", "report"):
            g.add_node(name, self._timed(name, getattr(self, name)))
        g.add_edge(START, "load")
        g.add_edge("load", "explore")
        g.add_edge("explore", "generate")
        g.add_edge("generate", "validate")
        g.add_edge("validate", "execute")
        g.add_edge("execute", "triage")
        g.add_conditional_edges("triage", self.route_after_triage, {"execute": "execute", "evaluate": "evaluate"})
        g.add_conditional_edges("evaluate", self.route_after_evaluate, {"strengthen": "strengthen", "report": "report"})
        g.add_edge("strengthen", "report")
        g.add_edge("report", END)
        return g.compile()


def _evidence(message: str) -> str:
    """The most informative line of a pytest failure: the failed assertion, else the first line."""
    lines = [ln.strip().removeprefix("E").strip() for ln in message.splitlines() if ln.strip()]
    for ln in lines:
        if ln.startswith("assert ") and "==" in ln:
            return ln[:300]
    for ln in lines:
        if "Error" in ln or "assert" in ln:
            return ln[:300]
    return lines[0][:300] if lines else ""


def _slug(text: str) -> str:
    from .stories import slugify

    return slugify(text)


def run_pipeline(
    project_path: Path, run_dir: Path, options: RunOptions, settings: Settings, emit: Emit | None = None, llm=None
) -> dict:
    emit = emit or (lambda stage, level, msg: print(f"[{level}] {stage}: {msg}", flush=True))
    run_dir.mkdir(parents=True, exist_ok=True)
    meter = UsageMeter()
    raw_llm = llm if llm is not None else make_llm(options.provider, settings)
    ctx = Context(
        project=load_project(project_path),
        run_dir=run_dir,
        options=options,
        settings=settings,
        emit=emit,
        llm=Metered(raw_llm, meter) if raw_llm is not None else None,
        meter=meter,
    )
    Pipeline(ctx).graph().invoke({"attempts": 0}, config={"recursion_limit": 40})
    return json.loads((run_dir / "report.json").read_text(encoding="utf-8"))


def graph_mermaid() -> str:
    from .config import get_settings

    ctx = Context(project=None, run_dir=Path("."), options=RunOptions(), settings=get_settings(),  # type: ignore[arg-type]
                  emit=lambda *a: None, llm=None, meter=UsageMeter())  # fmt: skip
    return Pipeline(ctx).graph().get_graph().draw_mermaid()


__all__ = ["RunOptions", "graph_mermaid", "run_pipeline", "to_dicts"]
