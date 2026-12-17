"""Measuring a suite: run it (API in-process, UI against a real server), with coverage,
then mutation testing of the API tests. Works for generated and hand-written suites alike."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .mutation import MutantResult, pytest_mutant_runner, run_mutants, score
from .project import Project
from .runner import RunResult, base_env, merge, run_pytest, serve


@dataclass
class SuiteKind:
    name: str  # generated | handwritten
    suite_dir: Path
    env_for: Callable[[str | None, bool], dict[str, str]]  # (base_url, inprocess) -> env


def generated_kind(project: Project, suite_dir: Path, heals_out: Path | None = None, healing: bool = True) -> SuiteKind:
    suite_dir = suite_dir.resolve()  # pytest runs with cwd=suite_dir, so every path we pass must be absolute
    heals_out = heals_out.resolve() if heals_out else None

    def env_for(base_url: str | None, inprocess: bool) -> dict[str, str]:
        env = base_env(project)
        env["REGENERIX_SPEC"] = str(project.spec_path)
        env["REGENERIX_API_KEY"] = project.api_key or ""
        env["REGENERIX_LOCATORS"] = str(suite_dir / "locators.json")
        env["REGENERIX_HEALING"] = "1" if healing else "0"
        if heals_out:
            env["REGENERIX_HEALS_OUT"] = str(heals_out)
        if inprocess and project.inprocess:
            env["REGENERIX_INPROCESS_APP"] = project.inprocess
        if base_url:
            env["REGENERIX_BASE_URL"] = base_url
        return env

    return SuiteKind("generated", suite_dir, env_for)


def handwritten_kind(project: Project) -> SuiteKind | None:
    if project.handwritten_dir is None or not project.handwritten_dir.exists():
        return None

    def env_for(base_url: str | None, inprocess: bool) -> dict[str, str]:
        env = base_env(project)
        for k, v in project.handwritten_env.items():
            env[k] = v.replace("{base_url}", base_url or "http://127.0.0.1:9")
        return env

    return SuiteKind("handwritten", project.handwritten_dir, env_for)


@dataclass
class CoverageSummary:
    line_pct: float = 0.0
    branch_pct: float = 0.0
    statements: int = 0
    covered_lines: int = 0
    branches: int = 0
    covered_branches: int = 0
    files: dict[str, float] = field(default_factory=dict)


def _coverage_json(data_files: list[Path], work: Path) -> CoverageSummary:
    existing = [str(f) for f in data_files if f.exists()]
    if not existing:
        return CoverageSummary()
    combined = work / ".coverage.combined"
    combined.unlink(missing_ok=True)
    subprocess.run(
        [sys.executable, "-m", "coverage", "combine", "--keep", f"--data-file={combined}", *existing],
        capture_output=True,
        check=False,
    )  # noqa: S603
    out = work / "coverage.json"
    subprocess.run(
        [sys.executable, "-m", "coverage", "json", f"--data-file={combined}", "-o", str(out)], capture_output=True, check=False
    )  # noqa: S603
    if not out.exists():
        return CoverageSummary()
    data = json.loads(out.read_text(encoding="utf-8"))
    t = data["totals"]
    return CoverageSummary(
        line_pct=round(100 * t["covered_lines"] / t["num_statements"], 1) if t["num_statements"] else 0.0,
        branch_pct=round(100 * t.get("covered_branches", 0) / t["num_branches"], 1) if t.get("num_branches") else 0.0,
        statements=t["num_statements"],
        covered_lines=t["covered_lines"],
        branches=t.get("num_branches", 0),
        covered_branches=t.get("covered_branches", 0),
        files={Path(f).name: round(v["summary"]["percent_covered"], 1) for f, v in data["files"].items()},
    )


def run_with_coverage(
    project: Project, kind: SuiteKind, work: Path, timeout: int, ui: bool = True
) -> tuple[RunResult, CoverageSummary]:
    work.mkdir(parents=True, exist_ok=True)
    cov_api, cov_ui = work / ".coverage.api", work / ".coverage.ui"
    for f in (cov_api, cov_ui):
        f.unlink(missing_ok=True)
    api = run_pytest(kind.suite_dir, kind.env_for(None, True), work / "junit-api.xml", "api", timeout=timeout,
                     coverage_file=cov_api, coverage_source=project.coverage_source)  # fmt: skip
    result = api
    if ui:
        with serve(project, coverage_file=cov_ui) as base_url:
            ui_res = run_pytest(kind.suite_dir, kind.env_for(base_url, False), work / "junit-ui.xml", "ui", timeout=timeout)
        result = merge(api, ui_res)
    return result, _coverage_json([cov_api, cov_ui], work)


def mutation_test(
    project: Project,
    kind: SuiteKind,
    baseline_failures: list[str],
    mutants,
    sources,
    timeout: int,
    workers: int,
    on_progress=None,
) -> list[MutantResult]:
    env = kind.env_for(None, True)
    runner = pytest_mutant_runner(kind.suite_dir, env, "api", baseline_failures, timeout)
    return run_mutants(mutants, sources, project.pythonpath, project.mutation_package, runner, workers, on_progress)


def summarize_mutation(results: list[MutantResult]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for r in results:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    return {"score": score(results), "total": len(results), **by_status}
