from pathlib import Path

import pytest

from regenerix.mutation import MutantResult, generate_mutants, run_mutants, score
from regenerix.validate import CodeRejected, check_test_code

GOOD = '''import pytest

@pytest.mark.api
def test_ok(api, auth):
    """Creates a claim"""
    resp = api.request("POST", "/api/claims", json={}, headers=auth)
    assert resp.status_code == 422

def test_ui(ui):
    ui.click("submit_button")
'''


def test_accepts_well_formed_tests():
    parsed = check_test_code(GOOD, {"submit_button"}, set())
    assert [p.name for p in parsed] == ["test_ok", "test_ui"]
    assert parsed[0].docstring == "Creates a claim"


@pytest.mark.parametrize("code,msg", [
    ("import os\ndef test_a(api): pass", "import of 'os'"),
    ("import subprocess as s\ndef test_a(api): pass", "subprocess"),
    ("def test_a(api): eval('1')", "eval"),
    ("def test_a(api): open('/etc/passwd')", "open"),
    ("def test_a(api): api.request('GET', 'http://evil.example/x')", "relative path"),
    ("def test_a(api): api.get(url)", "relative path"),
    ("def test_a(tmp_path): pass", "unknown fixtures"),
    ("def helper(): pass\ndef test_a(api): pass", "only test_ functions"),
    ("def test_a(ui): ui.click('nope')", "unknown locator key"),
    ("def test_a(ui): ui.page.goto('x')", "raw page"),
    ("x = 1\ndef test_a(api): pass", "unexpected top-level"),
    ("def test_a(api): ().__class__", "dunder"),
    ("def test_a(api): __builtins__['__import__']('os')", "dunder name '__builtins__'"),
    ("def test_a(api): x = {}; x['__import__']", "dunder string"),
    ("def test_a(api): vars(api)", "'vars'"),
    ("def test_a(api): type(api).mro()", "'type'"),
    ("def test_a(api):\n  pass\ndef test_a(api):\n  pass", "duplicate"),
    ("def test_a(api) pass", "syntax error"),
])  # fmt: skip
def test_rejects_unsafe_or_invalid_code(code, msg):
    with pytest.raises(CodeRejected, match=msg):
        check_test_code(code, {"submit_button"}, set())


def test_rejects_name_clash():
    with pytest.raises(CodeRejected, match="already exist"):
        check_test_code("def test_a(api): pass", None, {"test_a"})


SRC = '''LIMIT = 10


def classify(x, flag):
    """Docstring is never mutated."""
    if x > LIMIT and not flag:
        return "big"
    return f"small {x + 1}"
'''


def _pkg(tmp_path: Path) -> Path:
    pkg = tmp_path / "app"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "logic.py").write_text(SRC)
    return tmp_path


def test_generates_one_change_per_mutant(tmp_path: Path):
    root = _pkg(tmp_path)
    mutants, sources = generate_mutants(root, [("app/logic.py", ["compare", "arith", "number", "boolop", "not", "string"])])
    descs = {m.description for m in mutants}
    assert "10 -> 11" in descs and "Gt -> GtE" in descs and "And -> Or" in descs and "remove `not`" in descs
    assert "'big' -> 'XX'" in descs
    assert not any("Docstring" in m.description for m in mutants)
    assert not any(m.operator == "arith" for m in mutants)  # `x + 1` is inside an f-string: skipped
    for m in mutants:
        assert sources[m.id] != SRC
        compile(sources[m.id], "x", "exec")


def test_run_mutants_maps_exit_codes(tmp_path: Path):
    root = _pkg(tmp_path)
    mutants, sources = generate_mutants(root, [("app/logic.py", ["compare", "number", "boolop", "not", "string"])])
    assert len(mutants) == 5
    codes = iter([1, 0, 124, 5, 2] + [1] * 20)

    def fake_suite(path: Path):
        assert (path / "app" / "logic.py").exists()
        return next(codes), "test_x"

    results = run_mutants(mutants, sources, root, "app", fake_suite, workers=1)
    assert [r.status for r in results[:5]] == ["killed", "survived", "timeout", "survived", "error"]
    assert (root / "app" / "logic.py").read_text() == SRC  # original never touched


def test_score():
    rs = [MutantResult("a", "killed"), MutantResult("b", "survived"), MutantResult("c", "timeout"), MutantResult("d", "survived")]
    assert score(rs) == 50.0
    assert score([]) == 0.0
