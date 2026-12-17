from pathlib import Path

import pytest

from regenerix.spec import SpecError, load_spec, openapi_to_jsonschema, read_only_fields
from regenerix.stories import load_stories, parse_story

from .conftest import SPEC, SUT


def test_operations_and_example_pairing():
    spec = load_spec(SPEC)
    create = spec.op("createClaim")
    assert create.method == "POST" and create.secured
    assert create.expected_for("smallClaim")[0] == 201
    assert create.expected_for("lapsedPolicy")[0] == 409
    assert create.expected_for("lateClaim")[0] == 422
    assert spec.op("getPolicy").params_for("unknownPolicy") == {"policy_number": "POL-9999"}
    assert spec.op("getClaim").params_for("smallClaim") is None  # required path param without example
    assert spec.reset_op.operation_id == "resetData"
    assert spec.api_key_header == "X-API-Key"


def test_links_and_extensions():
    links = {lk.name: lk for lk in load_spec(SPEC).op("createClaim").responses[201].links}
    assert links["ApproveClaim"].expect == {"smallClaim": 409, "largeClaim": 200}
    assert links["GetClaim"].expect_default == 200


def test_refs_are_resolved_and_named():
    spec = load_spec(SPEC)
    resp = spec.op("getClaim").responses[200]
    assert resp.schema_name == "Claim"
    assert read_only_fields(resp.schema) == {"id", "created_at"}


def test_jsonschema_conversion_handles_nullable():
    js = openapi_to_jsonschema({"type": "object", "properties": {"a": {"type": "string", "nullable": True, "readOnly": True}}})
    assert js["properties"]["a"]["type"] == ["string", "null"]
    assert "readOnly" not in js["properties"]["a"]


def test_rejects_non_openapi3(tmp_path: Path):
    bad = tmp_path / "s.yaml"
    bad.write_text("swagger: '2.0'\n")
    with pytest.raises(SpecError, match="OpenAPI 3"):
        load_spec(bad)


def test_story_parsing():
    stories = {s.slug: s for s in load_stories(SUT / "stories")}
    fc = stories["file_claim"]
    assert fc.title == "File a claim"
    assert len(fc.acceptance) == 4
    assert len(fc.scenarios) == 5
    first = fc.scenarios[0]
    assert first.steps[0].keyword == "Given" and first.steps[0].text == "I open the app"


def test_story_without_gherkin_has_no_scenarios():
    s = parse_story("# Story: X\n\nAs a user I want things.\n", "x")
    assert s.scenarios == [] and s.narrative.startswith("As a user")
