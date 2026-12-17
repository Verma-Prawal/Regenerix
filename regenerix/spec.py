"""OpenAPI 3.0 loading: $ref resolution and a flat view of operations, examples and links.

Convention used by the generator (plain OpenAPI, no custom syntax needed):
a *named example* on the request body or a parameter is paired with the response example
of the same name; the status code that holds that response example is the expected status.
Optional extensions: `x-expect` / `x-expect-default` on links, `x-regenerix-reset` on a reset operation.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


class SpecError(ValueError):
    pass


@dataclass
class Param:
    name: str
    location: str  # path | query | header
    required: bool
    schema: dict[str, Any]
    examples: dict[str, Any] = field(default_factory=dict)


@dataclass
class Link:
    name: str
    operation_id: str
    parameters: dict[str, str]
    expect: dict[str, int]
    expect_default: int | None


@dataclass
class Response:
    status: int
    schema: dict[str, Any] | None
    schema_name: str | None
    examples: dict[str, Any]
    links: list[Link]


@dataclass
class Operation:
    operation_id: str
    method: str
    path: str
    tags: list[str]
    params: list[Param]
    body_schema: dict[str, Any] | None
    body_schema_name: str | None
    body_examples: dict[str, Any]
    responses: dict[int, Response]
    secured: bool
    is_reset: bool
    summary: str = ""

    def example_names(self) -> list[str]:
        names: list[str] = list(self.body_examples)
        for p in self.params:
            names += [n for n in p.examples if n not in names]
        return names

    def expected_for(self, example: str) -> tuple[int, Any] | None:
        for status in sorted(self.responses):
            r = self.responses[status]
            if example in r.examples:
                return status, r.examples[example]
        return None

    def params_for(self, example: str) -> dict[str, Any] | None:
        values: dict[str, Any] = {}
        for p in self.params:
            if example in p.examples:
                values[p.name] = p.examples[example]
            elif p.required and p.location == "path":
                return None
        return values

    def success_status(self) -> int | None:
        ok = [s for s in self.responses if 200 <= s < 300]
        return min(ok) if ok else None


@dataclass
class Spec:
    title: str
    version: str
    description: str
    operations: list[Operation]
    schemas: dict[str, Any]
    api_key_header: str | None
    raw: dict[str, Any]

    def op(self, operation_id: str) -> Operation | None:
        return next((o for o in self.operations if o.operation_id == operation_id), None)

    @property
    def reset_op(self) -> Operation | None:
        return next((o for o in self.operations if o.is_reset), None)


def _resolve(node: Any, root: dict, seen: tuple[str, ...] = ()) -> Any:
    """Inline local $refs. Remembers the schema name under 'x-ref-name' for readable test output."""
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if not ref.startswith("#/"):
                raise SpecError(f"Only local $refs are supported: {ref}")
            if ref in seen:
                return {"x-ref-name": ref.rsplit("/", 1)[-1]}  # recursive schema: stop expanding
            target: Any = root
            for part in ref[2:].split("/"):
                target = target[part]
            out = _resolve(copy.deepcopy(target), root, (*seen, ref))
            if isinstance(out, dict):
                out.setdefault("x-ref-name", ref.rsplit("/", 1)[-1])
            return out
        return {k: _resolve(v, root, seen) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve(v, root, seen) for v in node]
    return node


def _examples(container: dict | None) -> dict[str, Any]:
    if not container:
        return {}
    out = {name: ex.get("value") for name, ex in (container.get("examples") or {}).items() if isinstance(ex, dict)}
    if "example" in container and "default" not in out:
        out["default"] = container["example"]
    return out


def load_spec(path: Path) -> Spec:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SpecError(f"Could not read OpenAPI spec: {exc}") from exc
    if not isinstance(raw, dict) or not str(raw.get("openapi", "")).startswith("3."):
        raise SpecError("Only OpenAPI 3.x specs are supported.")
    doc = _resolve(raw, raw)

    api_key_header = None
    for scheme in ((doc.get("components") or {}).get("securitySchemes") or {}).values():
        if scheme.get("type") == "apiKey" and scheme.get("in") == "header":
            api_key_header = scheme.get("name")
    global_security = bool(doc.get("security"))

    ops: list[Operation] = []
    for path, item in (doc.get("paths") or {}).items():
        shared = item.get("parameters", [])
        for method in HTTP_METHODS:
            if method not in item:
                continue
            o = item[method]
            params = [
                Param(p["name"], p.get("in", "query"), bool(p.get("required")), p.get("schema", {}), _examples(p))
                for p in [*shared, *o.get("parameters", [])]
            ]
            body = ((o.get("requestBody") or {}).get("content") or {}).get("application/json")
            responses: dict[int, Response] = {}
            for status, r in (o.get("responses") or {}).items():
                if not str(status).isdigit():
                    continue
                content = (r.get("content") or {}).get("application/json") or {}
                schema = content.get("schema")
                links = [
                    Link(
                        name,
                        lk.get("operationId", ""),
                        lk.get("parameters", {}),
                        {k: int(v) for k, v in (lk.get("x-expect") or {}).items()},
                        int(lk["x-expect-default"]) if "x-expect-default" in lk else None,
                    )
                    for name, lk in (r.get("links") or {}).items()
                ]
                responses[int(status)] = Response(
                    int(status), schema, (schema or {}).get("x-ref-name"), _examples(content), links
                )
            security = o.get("security", None)
            ops.append(
                Operation(
                    operation_id=o.get("operationId") or f"{method}_{path.strip('/').replace('/', '_')}",
                    method=method.upper(),
                    path=path,
                    tags=o.get("tags", []),
                    params=params,
                    body_schema=(body or {}).get("schema"),
                    body_schema_name=((body or {}).get("schema") or {}).get("x-ref-name"),
                    body_examples=_examples(body),
                    responses=responses,
                    secured=bool(security) if security is not None else global_security,
                    is_reset=bool(o.get("x-regenerix-reset")),
                    summary=o.get("summary", ""),
                )
            )
    if not ops:
        raise SpecError("The spec defines no operations.")
    info = doc.get("info") or {}
    return Spec(
        title=info.get("title", "API"),
        version=str(info.get("version", "")),
        description=info.get("description", ""),
        operations=ops,
        schemas=(doc.get("components") or {}).get("schemas") or {},
        api_key_header=api_key_header,
        raw=raw,
    )


def openapi_to_jsonschema(schema: dict[str, Any], response: bool = True) -> dict[str, Any]:
    """OpenAPI 3.0 schema -> JSON Schema: handle nullable, drop OpenAPI-only keys."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("x-ref-name", "example", "examples", "readOnly", "writeOnly", "xml", "discriminator") or k.startswith("x-"):
            continue
        if k == "properties":
            out[k] = {pk: openapi_to_jsonschema(pv, response) for pk, pv in v.items()}
        elif k in ("items", "additionalProperties", "not") and isinstance(v, dict):
            out[k] = openapi_to_jsonschema(v, response)
        elif k in ("allOf", "anyOf", "oneOf"):
            out[k] = [openapi_to_jsonschema(s, response) for s in v]
        elif k == "nullable":
            continue
        else:
            out[k] = v
    if schema.get("nullable") and "type" in out:
        out["type"] = [out["type"], "null"]
    return out


def read_only_fields(schema: dict[str, Any] | None) -> set[str]:
    if not schema:
        return set()
    return {k for k, v in (schema.get("properties") or {}).items() if isinstance(v, dict) and v.get("readOnly")}
