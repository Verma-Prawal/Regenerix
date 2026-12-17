"""Target project description (regenerix.yaml)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ProjectError(ValueError):
    pass


@dataclass
class MutationTarget:
    file: str
    operators: list[str]


@dataclass
class Project:
    root: Path
    name: str
    spec_path: Path
    stories_dir: Path | None
    pythonpath: Path
    inprocess: str | None
    serve_module: str
    serve_args: list[str]
    health: str
    env: dict[str, str]
    ui_version_env: str | None
    api_key: str | None
    handwritten_dir: Path | None
    handwritten_env: dict[str, str]
    coverage_source: str | None
    mutation_package: str | None
    mutation_targets: list[MutationTarget] = field(default_factory=list)
    mutation_exclude_functions: list[str] = field(default_factory=list)


def load_project(path: Path) -> Project:
    path = Path(path).resolve()
    if path.is_dir():
        path = path / "regenerix.yaml"
    try:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ProjectError(f"Cannot read project file {path}: {exc}") from exc
    root = path.parent
    app = raw.get("app") or {}
    serve = app.get("serve") or {}
    hw = raw.get("handwritten") or {}
    mut = raw.get("mutation") or {}

    def rel(p: str | None) -> Path | None:
        return (root / p).resolve() if p else None

    spec_path = rel(raw.get("spec"))
    if spec_path is None or not spec_path.exists():
        raise ProjectError("regenerix.yaml must point `spec` at an existing OpenAPI file")
    return Project(
        root=root,
        name=raw.get("name", root.name),
        spec_path=spec_path,
        stories_dir=rel(raw.get("stories")),
        pythonpath=rel(app.get("pythonpath", ".")) or root,
        inprocess=app.get("inprocess"),
        serve_module=serve.get("module", "uvicorn"),
        serve_args=[str(a) for a in serve.get("args", [])],
        health=app.get("health", "/health"),
        env={k: str(v) for k, v in (app.get("env") or {}).items()},
        ui_version_env=app.get("ui_version_env"),
        api_key=app.get("api_key"),
        handwritten_dir=rel(hw.get("dir")),
        handwritten_env={k: str(v) for k, v in (hw.get("env") or {}).items()},
        coverage_source=(raw.get("coverage") or {}).get("source"),
        mutation_package=mut.get("package"),
        mutation_exclude_functions=list(mut.get("exclude_functions", [])),
        mutation_targets=[
            MutationTarget(t["file"], t.get("operators", ["compare", "arith", "number", "boolop", "not", "string"]))
            for t in mut.get("targets", [])
        ],
    )
