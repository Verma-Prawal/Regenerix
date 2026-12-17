import ast
from pathlib import Path

from regenerix.gen_api import _constraint_cases, generate_api_tests
from regenerix.spec import load_spec

from .conftest import SPEC


def _by_name():
    return {t.name: t for t in generate_api_tests(load_spec(SPEC))}


def test_all_origins_present_and_code_compiles():
    tests = generate_api_tests(load_spec(SPEC))
    origins = {t.origin for t in tests}
    assert origins == {"spec-example", "spec-constraint", "spec-security", "spec-link", "spec-smoke"}
    assert len({t.name for t in tests}) == len(tests)
    for t in tests:
        ast.parse(t.code)
        assert t.code.startswith("@pytest.mark.api")


def test_example_test_asserts_business_values_and_skips_read_only():
    code = _by_name()["test_createClaim__smallClaim"].code
    assert "assert resp.status_code == 201" in code
    assert "assert body['payout_estimate'] == 2000" in code
    assert "assert 'id' in body" in code  # readOnly: presence only
    assert "check.schema(body, 'Claim')" in code


def test_error_example_checks_code_not_wording():
    code = _by_name()["test_createClaim__lapsedPolicy"].code
    assert "assert body['code'] == 'POLICY_LAPSED'" in code
    assert "assert body.get('detail')" in code


def test_link_chain_uses_created_id_and_expected_status():
    code = _by_name()["test_createClaim__largeClaim__then_approveClaim"].code
    assert "claim_id_value = created.json()['id']" in code
    assert "f'/api/claims/{claim_id_value}/approve'" in code
    assert "assert resp.status_code == 200" in code
    assert "assert body['id'] == claim_id_value" in code


def test_security_test_sends_no_key():
    code = _by_name()["test_createClaim__requires_api_key"].code
    assert "headers=auth" not in code and "== 401" in code


def test_constraint_values():
    cases = {c[0]: c for c in _constraint_cases("amount", {"type": "number", "minimum": 1, "maximum": 10})}
    assert cases["below_minimum"][1] == 0 and cases["below_minimum"][2] is False
    assert cases["at_maximum"][1] == 10 and cases["at_maximum"][2] is True
    s = {c[0]: c for c in _constraint_cases("d", {"type": "string", "minLength": 3, "pattern": "^A$"})}
    assert s["below_min_length"][1] == "xx"
    assert s["pattern_mismatch"][1] != "A"


def test_no_negative_tests_without_documented_validation_status(tmp_path: Path):
    spec = tmp_path / "s.yaml"
    spec.write_text("""openapi: 3.0.3
info: {title: T, version: '1'}
paths:
  /things:
    post:
      operationId: makeThing
      requestBody:
        content:
          application/json:
            schema: {type: object, required: [n], properties: {n: {type: integer, minimum: 1}}}
            examples: {ok: {value: {n: 2}}}
      responses:
        '201':
          description: ok
          content:
            application/json:
              examples: {ok: {value: {n: 2}}}
""")
    tests = generate_api_tests(load_spec(spec))
    names = {t.name for t in tests}
    assert "test_makeThing__ok" in names
    assert "test_makeThing__n_at_minimum" in names  # valid boundary still tested
    assert not any("below_minimum" in n or "missing" in n for n in names)  # no 400/422 documented
