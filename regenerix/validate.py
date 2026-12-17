"""Static checks on LLM-written test code before it is ever executed.

Model output is untrusted. A test file is accepted only if it parses, defines only `test_*`
functions that use the suite's fixtures, imports nothing outside a small allowlist, calls no
dangerous builtins, sends HTTP requests only to relative paths of the system under test, and
refers only to UI locator keys that exist in the catalogue.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .models import GeneratedTest

ALLOWED_IMPORTS = {"pytest", "re", "json", "datetime", "math", "decimal", "typing"}
ALLOWED_FIXTURES = {"api", "auth", "check", "ui"}
FORBIDDEN_NAMES = {
    "eval",
    "exec",
    "compile",
    "open",
    "__import__",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "getattr",
    "setattr",
    "delattr",
    "vars",
    "dir",
    "type",
}
UI_METHODS = {"fill", "select", "click", "expect_text", "expect_no_text", "locate"}


class CodeRejected(ValueError):
    pass


@dataclass
class ParsedTest:
    name: str
    source: str
    fixtures: list[str]
    docstring: str


def check_test_code(code: str, catalog_keys: set[str] | None = None, known_names: set[str] | None = None) -> list[ParsedTest]:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise CodeRejected(f"syntax error on line {exc.lineno}: {exc.msg}") from exc

    tests: list[ParsedTest] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for m in mods:
                if m.split(".")[0] not in ALLOWED_IMPORTS:
                    raise CodeRejected(f"import of {m!r} is not allowed")
        elif isinstance(node, ast.FunctionDef):
            if not node.name.startswith("test_"):
                raise CodeRejected(f"only test_ functions are allowed, found {node.name!r}")
            fixtures = [a.arg for a in node.args.args]
            bad = set(fixtures) - ALLOWED_FIXTURES
            if bad:
                raise CodeRejected(f"{node.name}: unknown fixtures {sorted(bad)}")
            tests.append(
                ParsedTest(
                    node.name, ast.get_source_segment(code, node, padded=False) or "", fixtures, ast.get_docstring(node) or ""
                )
            )
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        else:
            raise CodeRejected(f"unexpected top-level statement on line {node.lineno}")

    if not tests:
        raise CodeRejected("no test functions found")

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise CodeRejected(f"use of {node.id!r} is not allowed")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise CodeRejected(f"dunder name {node.id!r} is not allowed")  # e.g. __builtins__["__import__"]
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"__\w+__", node.value):
            raise CodeRejected(f"dunder string {node.value!r} is not allowed")  # lookups by name, e.g. d["__class__"]
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ui" and node.attr == "page":
            raise CodeRejected("tests must use ui.* helpers, not the raw page")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise CodeRejected(f"dunder attribute access {node.attr!r} is not allowed")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            owner, method = node.func.value.id, node.func.attr
            if owner == "api":
                _check_api_call(method, node)
            if owner == "ui" and method in UI_METHODS and catalog_keys is not None:
                first = node.args[0] if node.args else None
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    raise CodeRejected(f"ui.{method} must use a literal locator key")
                if first.value not in catalog_keys:
                    raise CodeRejected(f"unknown locator key {first.value!r}")

    names = [t.name for t in tests]
    if len(set(names)) != len(names):
        raise CodeRejected("duplicate test names")
    clash = set(names) & (known_names or set())
    if clash:
        raise CodeRejected(f"test names already exist in the suite: {sorted(clash)}")
    return tests


def _check_api_call(method: str, node: ast.Call) -> None:
    if method not in {"request", "get", "post", "put", "patch", "delete"}:
        raise CodeRejected(f"api.{method} is not allowed")
    url = (
        node.args[1]
        if method == "request" and len(node.args) > 1
        else (node.args[0] if node.args and method != "request" else None)
    )
    if url is None:
        raise CodeRejected("api call without a URL")
    if isinstance(url, ast.Constant):
        ok = isinstance(url.value, str) and url.value.startswith("/")
    elif isinstance(url, ast.JoinedStr):
        head = url.values[0] if url.values else None
        ok = isinstance(head, ast.Constant) and str(head.value).startswith("/")
    else:
        ok = False
    if not ok:
        raise CodeRejected("api calls must use a relative path starting with '/' (no absolute URLs)")


def to_generated(parsed: list[ParsedTest], kind: str, origin: str, group: str, source_ref: str) -> list[GeneratedTest]:
    out = []
    for p in parsed:
        marker = f"@pytest.mark.{kind}"
        code = p.source if p.source.lstrip().startswith("@") else f"{marker}\n{p.source}"
        if marker not in code:
            code = f"{marker}\n{code}"
        title = (p.docstring.splitlines()[0] if p.docstring else p.name.replace("_", " "))[:200]
        out.append(GeneratedTest(p.name, kind, origin, title, code, group, source_ref))
    return out
