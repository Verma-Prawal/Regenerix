"""AST mutation testing.

A mutant is the application with exactly one small change (`>` becomes `>=`, `+` becomes `-`,
50000 becomes 50001, `and` becomes `or`, ...). A test suite "kills" a mutant when at least
one of its tests fails on it. Mutation score = killed / total: how many realistic bugs the
suite would actually catch. Coverage only says code ran; mutation score says it was checked.

Each mutant runs in a fresh copy of the application package placed first on PYTHONPATH,
with the suite's API tests in-process, `-x` (stop at first failure) and a timeout.
Tests that already fail on the unchanged code are deselected so they cannot "kill" anything.
"""

from __future__ import annotations

import ast
import copy
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

_CMP_SWAP = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}
_ARITH_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult}
_CONSTRAINT_KWARGS = {"ge", "gt", "le", "lt", "min_length", "max_length", "status_code"}


@dataclass
class Mutant:
    id: str
    file: str
    line: int
    operator: str
    description: str
    original: str
    mutated: str
    context: str = ""


@dataclass
class MutantResult:
    id: str
    status: str  # killed | survived | timeout | error
    killed_by: str = ""
    duration_s: float = 0.0


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _in_fstring(node: ast.AST, parents: dict) -> bool:
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.JoinedStr):
            return True
    return False


def _is_docstring(node: ast.AST, parents: dict) -> bool:
    p = parents.get(node)
    if not isinstance(p, ast.Expr):
        return False
    owner = parents.get(p)
    return (
        isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and owner.body and owner.body[0] is p
    )


def _enclosing_function(node: ast.AST, parents: dict) -> str | None:
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node.name
    return None


def _sites(tree: ast.AST, operators: set[str], exclude_functions: set[str] | None = None) -> list[tuple[int, str, str]]:
    """Deterministic list of (node index in ast.walk order, operator, description)."""
    parents = _parents(tree)
    out = []
    for idx, node in enumerate(ast.walk(tree)):
        if exclude_functions and _enclosing_function(node, parents) in exclude_functions:
            continue  # e.g. test-support or static-file routes: mutants there are noise
        if _in_fstring(node, parents):
            continue  # message formatting, not behaviour
        if isinstance(node, ast.Compare) and "compare" in operators:
            for i, op in enumerate(node.ops):
                if type(op) in _CMP_SWAP:
                    out.append((idx, f"compare:{i}", f"{type(op).__name__} -> {_CMP_SWAP[type(op)].__name__}"))
        elif isinstance(node, (ast.BinOp, ast.AugAssign)) and "arith" in operators and type(node.op) in _ARITH_SWAP:
            out.append((idx, "arith", f"{type(node.op).__name__} -> {_ARITH_SWAP[type(node.op)].__name__}"))
        elif isinstance(node, ast.BoolOp) and "boolop" in operators:
            out.append((idx, "boolop", f"{type(node.op).__name__} -> {'Or' if isinstance(node.op, ast.And) else 'And'}"))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not) and "not" in operators:
            out.append((idx, "not", "remove `not`"))
        elif isinstance(node, ast.Constant) and not _is_docstring(node, parents):
            v = node.value
            parent = parents.get(node)
            is_num = isinstance(v, (int, float)) and not isinstance(v, bool)
            if is_num and "number" in operators:
                out.append((idx, "number", f"{v} -> {v + 1}"))
            elif is_num and "constraint" in operators and isinstance(parent, ast.keyword) and parent.arg in _CONSTRAINT_KWARGS:
                out.append((idx, "constraint", f"{parent.arg}={v} -> {v + 1}"))
            elif isinstance(v, str) and "string" in operators and isinstance(parent, (ast.Compare, ast.Return)):
                out.append((idx, "string", f"{v!r} -> 'XX'"))
    return out


def _apply(tree: ast.AST, idx: int, op: str) -> ast.AST:
    mutated = copy.deepcopy(tree)
    node = list(ast.walk(mutated))[idx]
    if op.startswith("compare:"):
        i = int(op.split(":")[1])
        node.ops[i] = _CMP_SWAP[type(node.ops[i])]()
    elif op == "arith":
        node.op = _ARITH_SWAP[type(node.op)]()
    elif op == "boolop":
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
    elif op == "not":
        parents = _parents(mutated)
        parent = parents[node]
        for field, value in ast.iter_fields(parent):
            if value is node:
                setattr(parent, field, node.operand)
            elif isinstance(value, list):
                setattr(parent, field, [node.operand if v is node else v for v in value])
    elif op in ("number", "constraint"):
        node.value = node.value + 1
    elif op == "string":
        node.value = "XX"
    return ast.fix_missing_locations(mutated)


def _display_line(tree: ast.AST, line: int) -> str | None:
    """Readable code for the line a mutant changed: the statement, the if/while header, or the decorator."""
    best = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                if dec.lineno <= line <= (dec.end_lineno or dec.lineno):
                    return "@" + ast.unparse(dec)
        if isinstance(node, ast.stmt) and node.lineno <= line <= (node.end_lineno or node.lineno):
            if best is None or (node.end_lineno - node.lineno) <= (best.end_lineno - best.lineno):
                best = node
    if best is None:
        return None
    if isinstance(best, (ast.If, ast.While)):
        return f"{'if' if isinstance(best, ast.If) else 'while'} {ast.unparse(best.test)}:"
    if isinstance(best, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return f"def {best.name}({ast.unparse(best.args)}):"
    return ast.unparse(best)


def _function_source(source: str, tree: ast.AST, line: int) -> str:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= (node.end_lineno or 0):
            seg = ast.get_source_segment(source, node) or ""
            return seg[:1500]
    return ""


def generate_mutants(
    package_root: Path, targets: list[tuple[str, list[str]]], exclude_functions: set[str] | None = None
) -> tuple[list[Mutant], dict[str, str]]:
    """Return mutants plus the mutated source of each (keyed by mutant id)."""
    mutants: list[Mutant] = []
    sources: dict[str, str] = {}
    for rel, operators in targets:
        path = package_root / rel
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        nodes = list(ast.walk(tree))
        for n, (idx, op, desc) in enumerate(_sites(tree, set(operators), exclude_functions), start=1):
            mutated_tree = _apply(tree, idx, op)
            try:
                code = ast.unparse(mutated_tree)
                compile(code, rel, "exec")
            except (SyntaxError, ValueError):
                continue
            line = getattr(nodes[idx], "lineno", 0)
            original = _display_line(tree, line) or source.splitlines()[line - 1].strip()
            mutated = _display_line(mutated_tree, line) or desc
            mid = f"{Path(rel).stem}-{n:03d}"
            mutants.append(
                Mutant(
                    id=mid,
                    file=rel,
                    line=line,
                    operator=op.split(":")[0],
                    description=desc,
                    original=original,
                    mutated=mutated,
                    context=_function_source(source, tree, line),
                )
            )
            sources[mid] = code
    return mutants, sources


def run_mutants(
    mutants: list[Mutant],
    sources: dict[str, str],
    package_root: Path,
    package: str,
    run_suite: Callable[[Path], tuple[int, str]],
    workers: int = 2,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[MutantResult]:
    """`run_suite(pythonpath_dir)` runs the tests with the mutated package first on PYTHONPATH
    and returns (exit_code, first failing test id). Exit code 124 means timeout."""
    results: dict[str, MutantResult] = {}
    done = 0

    def one(m: Mutant) -> MutantResult:
        with tempfile.TemporaryDirectory(prefix="regenerix-mutant-") as tmp:
            dest = Path(tmp) / package
            shutil.copytree(package_root / package, dest, ignore=shutil.ignore_patterns("__pycache__", "static"))
            (dest.parent / m.file).write_text(sources[m.id], encoding="utf-8")
            static = package_root / package / "static"
            if static.exists():
                (dest / "static").symlink_to(static)
            start = time.monotonic()
            code, first_fail = run_suite(Path(tmp))
            dur = round(time.monotonic() - start, 2)
        if code == 124:
            return MutantResult(m.id, "timeout", "", dur)
        if code in (0, 5):  # 5 = no tests selected: nothing checked the mutant
            return MutantResult(m.id, "survived", "", dur)
        if code == 1:
            return MutantResult(m.id, "killed", first_fail, dur)
        return MutantResult(m.id, "error", first_fail, dur)  # crash/import error: the mutant broke the app

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for res in pool.map(one, mutants):
            results[res.id] = res
            done += 1
            if on_progress:
                on_progress(done, len(mutants))
    return [results[m.id] for m in mutants]


def score(results: list[MutantResult]) -> float:
    if not results:
        return 0.0
    detected = sum(r.status in ("killed", "timeout", "error") for r in results)
    return round(100 * detected / len(results), 1)


def pytest_mutant_runner(suite_dir: Path, env: dict[str, str], marker: str, deselect: list[str], timeout: int):
    """Build the `run_suite` callable for run_mutants."""
    import os

    def run(pythonpath_dir: Path) -> tuple[int, str]:
        e = dict(env)
        e["PYTHONPATH"] = os.pathsep.join([str(pythonpath_dir), *[p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]])
        cmd = [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "-m", marker, "--tb=no", "-rf"]
        for d in deselect:
            cmd += ["--deselect", d]
        try:
            proc = subprocess.run(cmd, cwd=suite_dir, env=e, capture_output=True, text=True, timeout=timeout)  # noqa: S603
        except subprocess.TimeoutExpired:
            return 124, ""
        first = next((ln.split(" ", 1)[1].split(" - ")[0] for ln in proc.stdout.splitlines() if ln.startswith("FAILED ")), "")
        return proc.returncode, first

    return run


def to_dicts(mutants: list[Mutant]) -> list[dict]:
    return [asdict(m) for m in mutants]
