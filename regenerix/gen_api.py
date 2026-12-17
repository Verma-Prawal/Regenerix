"""Deterministic API test generation from an OpenAPI spec.

Sources of tests, all derived from the spec alone:
  spec-example     named request example paired with the same-named response example
  spec-constraint  boundary and invalid values from schema constraints (only if 400/422 is documented)
  spec-security    secured operation called without credentials -> 401
  spec-link        response links: create a resource, then call the linked operation
  spec-smoke       operations without examples: documented success status and schema
Tests are rendered as plain, readable pytest functions (no data-driven loops) so a reviewer
can read each one as if a person wrote it.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from .models import GeneratedTest
from .spec import Operation, Spec, read_only_fields


def _ident(text: str) -> str:
    s = re.sub(r"\W+", "_", text).strip("_")
    return s if not s[:1].isdigit() else f"t_{s}"


def _py(value: Any) -> str:
    return repr(value)


def _url_expr(op: Operation, params: dict[str, Any], dynamic: dict[str, str] | None = None) -> str:
    """Python expression for the request path. dynamic maps a path param to a variable name."""
    path = op.path
    dynamic = dynamic or {}
    has_dynamic = False
    for p in op.params:
        if p.location != "path":
            continue
        if p.name in dynamic:
            path = path.replace("{" + p.name + "}", "{" + dynamic[p.name] + "}")
            has_dynamic = True
        elif p.name in params:
            path = path.replace("{" + p.name + "}", str(params[p.name]))
    return f"f{_py(path)}" if has_dynamic else _py(path)


def _query(op: Operation, params: dict[str, Any]) -> dict[str, Any]:
    return {p.name: params[p.name] for p in op.params if p.location == "query" and p.name in params}


def _call(op: Operation, url: str, body: Any = None, query: dict | None = None, with_auth: bool = True, var: str = "resp") -> str:
    args = [_py(op.method), url]
    if body is not None:
        args.append(f"json={_py(body)}")
    if query:
        args.append(f"params={_py(query)}")
    if op.secured and with_auth:
        args.append("headers=auth")
    return f"    {var} = api.request({', '.join(args)})"


def _fixtures(op: Operation, with_auth: bool = True, schema: bool = True) -> str:
    fx = ["api"]
    if op.secured and with_auth:
        fx.append("auth")
    if schema:
        fx.append("check")
    return ", ".join(fx)


def _response_asserts(op: Operation, status: int, example: Any, var: str = "resp") -> list[str]:
    lines = [f"    assert {var}.status_code == {status}, {var}.text"]
    resp = op.responses.get(status)
    if resp is None or resp.schema is None or status == 204:
        return lines
    lines.append(f"    body = {var}.json()")
    if resp.schema_name:
        lines.append(f"    check.schema(body, {_py(resp.schema_name)})")
    if isinstance(example, dict):
        ro = read_only_fields(resp.schema)
        for k, v in example.items():
            if k in ro:
                lines.append(f"    assert {_py(k)} in body")
            elif k == "detail" and status >= 400:
                lines.append("    assert body.get('detail')")  # wording may change; the code is the contract
            else:
                lines.append(f"    assert body[{_py(k)}] == {_py(v)}")
    return lines


def _test(name: str, group: str, origin: str, ref: str, title: str, fixtures: str, body_lines: list[str]) -> GeneratedTest:
    doc = title.replace("\\", "\\\\").replace('"', "'")  # regex patterns in titles must not turn into escape sequences
    code = "\n".join([
        "@pytest.mark.api",
        f"def {name}({fixtures}):",
        f'    """{doc}"""',
        *body_lines,
    ])  # fmt: skip
    return GeneratedTest(name=name, kind="api", origin=origin, title=title, code=code, group=group, source_ref=ref)


def _group(op: Operation) -> str:
    return _ident(op.tags[0]) if op.tags else "misc"


def _valid_base(op: Operation) -> tuple[str, Any] | None:
    for name, value in op.body_examples.items():
        exp = op.expected_for(name)
        if exp and 200 <= exp[0] < 300 and op.params_for(name) is not None:
            return name, value
    return None


def _validation_status(op: Operation) -> int | None:
    for s in (422, 400):
        if s in op.responses:
            return s
    return None


def _invalid_for_pattern(pattern: str) -> str | None:
    for candidate in ("INVALID", "x", "123", "?", "@@@"):
        if not re.search(pattern, candidate):
            return candidate
    return None


def _constraint_cases(field: str, schema: dict[str, Any]) -> list[tuple[str, Any, bool, str]]:
    """(case id, value, is_valid, description) for one property."""
    cases: list[tuple[str, Any, bool, str]] = []
    t = schema.get("type")
    if t in ("number", "integer"):
        step = 1
        if "minimum" in schema:
            m = schema["minimum"]
            cases += [("at_minimum", m, True, f"{field} = minimum ({m}) is accepted"),
                      ("below_minimum", m - step, False, f"{field} below minimum ({m - step}) is rejected")]  # fmt: skip
        if "maximum" in schema:
            m = schema["maximum"]
            cases += [("at_maximum", m, True, f"{field} = maximum ({m}) is accepted"),
                      ("above_maximum", m + step, False, f"{field} above maximum ({m + step}) is rejected")]  # fmt: skip
        cases.append(("wrong_type", "not-a-number", False, f"{field} as a string is rejected"))
    if t == "string":
        if "minLength" in schema and schema["minLength"] > 0:
            n = schema["minLength"]
            cases += [("at_min_length", "x" * n, True, f"{field} with exactly {n} characters is accepted"),
                      ("below_min_length", "x" * (n - 1), False, f"{field} shorter than {n} characters is rejected")]  # fmt: skip
        if "maxLength" in schema:
            n = schema["maxLength"]
            cases += [("at_max_length", "x" * n, True, f"{field} with exactly {n} characters is accepted"),
                      ("above_max_length", "x" * (n + 1), False, f"{field} longer than {n} characters is rejected")]  # fmt: skip
        if "pattern" in schema:
            bad = _invalid_for_pattern(schema["pattern"])
            if bad is not None:
                cases.append(("pattern_mismatch", bad, False, f"{field} not matching {schema['pattern']} is rejected"))
        if "enum" in schema:
            cases.append(("not_in_enum", "__invalid__", False, f"{field} outside {schema['enum']} is rejected"))
        if schema.get("format") == "date":
            cases.append(("bad_date_format", "31/12/2026", False, f"{field} not in YYYY-MM-DD format is rejected"))
        cases.append(("wrong_type", 12345, False, f"{field} as a number is rejected"))
    return cases


def generate_api_tests(spec: Spec) -> list[GeneratedTest]:
    tests: list[GeneratedTest] = []
    for op in spec.operations:
        if op.is_reset:
            continue
        tests += _example_tests(op)
        tests += _constraint_tests(op)
        tests += _security_tests(op)
        tests += _link_tests(spec, op)
        if not op.example_names() and not any(p.required and p.location == "path" for p in op.params):
            tests += _smoke_tests(op)
    return _dedupe(tests)


def _example_tests(op: Operation) -> list[GeneratedTest]:
    out = []
    for name in op.example_names():
        expected = op.expected_for(name)
        params = op.params_for(name)
        if expected is None or params is None:
            continue
        status, example = expected
        body = op.body_examples.get(name)
        lines = [_call(op, _url_expr(op, params), body, _query(op, params))]
        lines += _response_asserts(op, status, example)
        title = f"{op.operation_id}: spec example '{name}' returns {status}"
        out.append(
            _test(
                f"test_{_ident(op.operation_id)}__{_ident(name)}",
                _group(op),
                "spec-example",
                op.operation_id,
                title,
                _fixtures(op),
                lines,
            )
        )
    return out


def _constraint_tests(op: Operation) -> list[GeneratedTest]:
    base = _valid_base(op)
    invalid_status = _validation_status(op)
    if base is None or op.body_schema is None:
        return []
    base_name, base_body = base
    ok_status = op.expected_for(base_name)[0]
    params = op.params_for(base_name) or {}
    schema = op.body_schema
    required = schema.get("required", [])
    out = []
    if invalid_status:
        for field in required:
            body = {k: v for k, v in base_body.items() if k != field}
            lines = [_call(op, _url_expr(op, params), body), f"    assert resp.status_code == {invalid_status}, resp.text"]
            out.append(_test(f"test_{_ident(op.operation_id)}__missing_{_ident(field)}", _group(op), "spec-constraint", op.operation_id,
                             f"{op.operation_id}: missing required '{field}' is rejected with {invalid_status}", _fixtures(op, schema=False), lines))  # fmt: skip
    for field, prop in (schema.get("properties") or {}).items():
        for case, value, valid, desc in _constraint_cases(field, prop):
            if not valid and not invalid_status:
                continue
            body = copy.deepcopy(base_body)
            body[field] = value
            status = ok_status if valid else invalid_status
            lines = [_call(op, _url_expr(op, params), body)]
            if valid:
                lines += _response_asserts(op, status, None)
            else:
                lines.append(f"    assert resp.status_code == {status}, resp.text")
            out.append(_test(f"test_{_ident(op.operation_id)}__{_ident(field)}_{case}", _group(op), "spec-constraint", op.operation_id,
                             f"{op.operation_id}: {desc}", _fixtures(op, schema=valid), lines))  # fmt: skip
    return out


def _security_tests(op: Operation) -> list[GeneratedTest]:
    if not op.secured or 401 not in op.responses:
        return []
    names = op.example_names()
    body = None
    params: dict[str, Any] | None = None
    for n in names:
        params = op.params_for(n)
        if params is not None:
            body = op.body_examples.get(n, body)
            break
    if params is None:
        if any(p.required and p.location == "path" for p in op.params):
            return []
        params = {}
    if op.body_schema is not None and body is None:
        body = next(iter(op.body_examples.values()), None)
    lines = [_call(op, _url_expr(op, params), body, with_auth=False), "    assert resp.status_code == 401, resp.text"]
    return [_test(f"test_{_ident(op.operation_id)}__requires_api_key", _group(op), "spec-security", op.operation_id,
                  f"{op.operation_id}: request without the API key is rejected with 401", "api", lines)]  # fmt: skip


def _link_tests(spec: Spec, op: Operation) -> list[GeneratedTest]:
    out = []
    for status, resp in op.responses.items():
        if not (200 <= status < 300) or not resp.links:
            continue
        for name in op.example_names():
            exp = op.expected_for(name)
            params = op.params_for(name)
            if exp is None or exp[0] != status or params is None:
                continue
            for link in resp.links:
                target = spec.op(link.operation_id)
                expected = link.expect.get(name, link.expect_default)
                if target is None or expected is None:
                    continue
                dynamic: dict[str, str] = {}
                setup = [_call(op, _url_expr(op, params), op.body_examples.get(name), _query(op, params), var="created"),
                         f"    assert created.status_code == {status}, created.text"]  # fmt: skip
                echo: list[tuple[str, str]] = []
                for pname, expr in link.parameters.items():
                    m = re.match(r"^\$response\.body#/(\w+)$", str(expr))
                    if not m:
                        break
                    var = f"{_ident(pname)}_value"
                    setup.append(f"    {var} = created.json()[{_py(m.group(1))}]")
                    dynamic[pname] = var
                    echo.append((m.group(1), var))
                else:
                    lines = setup + [_call(target, _url_expr(target, {}, dynamic), None)]
                    lines += _response_asserts(target, expected, None)
                    resp_schema = target.responses.get(expected) or None
                    if resp_schema is not None and resp_schema.schema and expected != 204 and expected < 300:
                        props = resp_schema.schema.get("properties") or {}
                        lines += [f"    assert body[{_py(f)}] == {v}" for f, v in echo if f in props]
                    fx = {"api", "check"} | ({"auth"} if op.secured or target.secured else set())
                    fixtures = ", ".join(x for x in ("api", "auth", "check") if x in fx)
                    title = f"{op.operation_id} '{name}' then {target.operation_id} returns {expected}"
                    out.append(_test(f"test_{_ident(op.operation_id)}__{_ident(name)}__then_{_ident(target.operation_id)}",
                                     _group(op), "spec-link", f"{op.operation_id}->{target.operation_id}", title, fixtures, lines))  # fmt: skip
    return out


def _smoke_tests(op: Operation) -> list[GeneratedTest]:
    status = op.success_status()
    if status is None:
        return []
    lines = [_call(op, _url_expr(op, {}), None)] + _response_asserts(op, status, None)
    return [_test(f"test_{_ident(op.operation_id)}__documented_success", _group(op), "spec-smoke", op.operation_id,
                  f"{op.operation_id}: returns its documented {status} response", _fixtures(op), lines)]  # fmt: skip


def _dedupe(tests: list[GeneratedTest]) -> list[GeneratedTest]:
    seen: dict[str, int] = {}
    for t in tests:
        if t.name in seen:
            seen[t.name] += 1
            new = f"{t.name}_{seen[t.name]}"
            t.code = t.code.replace(f"def {t.name}(", f"def {new}(", 1)
            t.name = new
        else:
            seen[t.name] = 1
    return tests
