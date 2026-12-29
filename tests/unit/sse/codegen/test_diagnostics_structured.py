import json
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Router,
    __version__,
    public,
)
from fastapi_canon.codegen.openapi import ContractError, export_schema, resolve_pointer
from fastapi_canon.sse.codegen import accepted_diagnostics, build_ir
from tests.fixtures.generation import run_generate, save_contract, stream_sdk
from tests.unit.sse.codegen.helpers import event_document


def diagnostic_document():
    document = event_document(str)
    operation = document["paths"]["/events"]["get"]
    operation["parameters"] = [
        {
            "name": "cursor",
            "in": "query",
            "schema": {
                "type": "string",
                "format": "uuid",
            },
        }
    ]
    media = operation["responses"]["200"]["content"]["text/event-stream"]
    media["itemSchema"]["properties"]["data"]["contentSchema"] = {
        "$ref": "#/components/schemas/Event",
    }
    document["components"] = {
        "schemas": {
            "Event": {
                "type": "object",
                "properties": {
                    "a/b~c": {"type": "string", "format": "date-time"},
                    "child": {"$ref": "#/components/schemas/Event"},
                },
            }
        }
    }
    return document


def test_inline_and_recursive_ref_diagnostics_have_exact_source_and_stable_identity():
    document = diagnostic_document()
    found = []
    build_ir(document, diagnostics=found)
    assert len(found) == 2
    assert {item.value for item in found} == {"uuid", "date-time"}
    assert any("a~1b~0c/format" in item.pointer for item in found)
    for item in found:
        assert resolve_pointer(document, "#" + item.pointer) == item.value
        assert item.keyword == "format"
        assert (item.operation_id, item.method, item.path, item.target) == (
            "events",
            "GET",
            "/events",
            "python",
        )
        assert item.id == replace(item, message="New wording").id
        assert item.id != replace(item, value="different").id
        for text in (item.pointer, item.value, "events", "GET /events", "python"):
            assert text in str(item)


def test_shared_schema_reports_each_affected_operation_and_skips_unused_schemas():
    document = diagnostic_document()
    document["paths"]["/other"] = {
        "get": {**document["paths"]["/events"]["get"], "operationId": "other"}
    }
    document["components"]["schemas"]["Unused"] = {"type": "string", "format": "email"}
    found = []
    build_ir(document, diagnostics=found)
    assert len(found) == 4
    assert {item.operation_id for item in found} == {"events", "other"}
    assert all(item.value != "email" for item in found)


def test_typescript_diagnoses_supported_python_constraints_without_sse_envelope_noise():
    document = event_document(str)
    document["paths"]["/events"]["get"]["parameters"] = [
        {
            "name": "name",
            "in": "query",
            "schema": {"type": "string", "minLength": 2},
        }
    ]
    python, typescript = [], []
    build_ir(document, diagnostics=python)
    build_ir(document, target="typescript", diagnostics=typescript)
    assert python == []
    assert len(typescript) == 1 and typescript[0].keyword == "minLength"


def test_boolean_schema_refs_and_path_item_overrides_keep_original_locations():
    document = diagnostic_document()
    document["components"]["schemas"]["Event"]["properties"]["anything"] = {
        "$ref": "#/components/schemas/Anything"
    }
    document["components"]["schemas"]["Anything"] = True
    document["components"]["pathItems"] = {"Base": {}}
    document["paths"]["/events"]["$ref"] = "#/components/pathItems/Base"
    found = []
    build_ir(document, diagnostics=found)
    assert len(found) == 2
    for item in found:
        assert resolve_pointer(document, "#" + item.pointer) == item.value


def test_duplicate_allowances_fail():
    found = []
    build_ir(diagnostic_document(), diagnostics=found)
    allowance = {"id": found[0].id, "reason": "Reviewed"}
    with pytest.raises(ContractError, match="Duplicate"):
        accepted_diagnostics(found, {"allow": [allowance, allowance]})


def test_strict_reports_accepts_reviewed_limits_and_rejects_changed_constraints(
    tmp_path,
):
    document = diagnostic_document()
    document["paths"]["/events"]["get"]["parameters"][0]["schema"]["format"] = (
        "hostname"
    )
    document["components"]["schemas"]["Event"]["properties"]["a/b~c"]["format"] = (
        "duration"
    )
    report, allowances = tmp_path / "report.json", tmp_path / "allow.json"
    save_contract(tmp_path, "openapi", document)
    output = tmp_path / "sdk"
    sdk = {
        **stream_sdk("python"),
        "strict": True,
        "diagnostics": "report.json",
    }
    with pytest.warns(UserWarning):
        assert run_generate(tmp_path, {"sdk": sdk}) == 2
    assert not output.exists()
    diagnostics = json.loads(report.read_text())["diagnostics"]
    assert len(diagnostics) == 2 and not any(item["accepted"] for item in diagnostics)
    allowances.write_text(
        json.dumps(
            {
                "allow": [
                    {
                        "id": item["id"],
                        "reason": "Upstream validates this reviewed format",
                    }
                    for item in diagnostics
                ]
            }
        ),
        encoding="utf-8",
    )
    sdk["allow-diagnostics"] = "allow.json"
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 0
    assert all(
        item["accepted"] for item in json.loads(report.read_text())["diagnostics"]
    )
    original = (output / "events.py").read_bytes()
    document["paths"]["/events"]["get"]["parameters"][0]["schema"]["format"] = "email"
    save_contract(tmp_path, "openapi", document)
    assert run_generate(tmp_path, {"sdk": sdk}) == 2
    assert (output / "events.py").read_bytes() == original
    assert any(
        item["value"] == "email"
        for item in json.loads(report.read_text())["diagnostics"]
    )


def canon_stream_document():
    router = Router(requires=public)

    async def follow(turn_id: str) -> AsyncIterator[int]:
        yield 1

    router.get(
        "/turns/{turn_id}/events",
        response_class=EventSourceResponse,
        raises=[
            Error(error=LookupError, status=404, code="turn_missing", title="Missing"),
            Error(
                error=PermissionError,
                status=403,
                code="forbidden",
                title="Forbidden",
            ),
        ],
        operation_id="follow",
    )(follow)
    return export_schema(
        Composition(
            features=[Feature(name="turns", routers=[router])],
            errors=ErrorOptions(type_base="urn:example:problem"),
        ).build(FastAPI())
    )


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_strict_generation_accepts_canon_problem_uris_without_allowances(
    tmp_path, language
):
    save_contract(tmp_path, "openapi", canon_stream_document())
    sdk = {
        **stream_sdk(language),
        "strict": True,
        "diagnostics": "report.json",
    }
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["diagnostics"] == []


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_application_problem_uri_format_keeps_its_diagnostic(language):
    document = canon_stream_document()
    schemas = document["components"]["schemas"]
    schemas["ConflictProblem"] = {
        "type": "object",
        "properties": {
            name: {"type": "string", "format": "uri-reference"}
            for name in ("type", "instance")
        },
    }
    operation = document["paths"]["/turns/{turn_id}/events"]["get"]
    operation["responses"]["409"] = {
        "description": "Conflict",
        "content": {
            "application/problem+json": {
                "schema": {"$ref": "#/components/schemas/ConflictProblem"}
            }
        },
    }
    found = []
    build_ir(document, target=language, diagnostics=found)
    assert {item.pointer for item in found} == {
        "/components/schemas/ConflictProblem/properties/instance/format",
        "/components/schemas/ConflictProblem/properties/type/format",
    }


@pytest.mark.parametrize(
    "allowances",
    [
        pytest.param([], id="non-object"),
        pytest.param({}, id="missing-allow"),
        pytest.param({"allow": {}}, id="allow-not-a-list"),
        pytest.param(
            {"allow": [{"id": "unknown", "reason": "reviewed"}]}, id="unknown-id"
        ),
        pytest.param({"allow": [{"id": "unknown", "reason": " "}]}, id="blank-reason"),
        pytest.param({"allow": [{"id": "unknown"}]}, id="missing-reason"),
    ],
)
def test_invalid_or_stale_allowances_fail(allowances):
    with pytest.raises(ContractError):
        accepted_diagnostics([], allowances)


@pytest.mark.parametrize(
    "target,backend", [("python", "httpx"), ("python", "httpx2"), ("typescript", None)]
)
def test_report_describes_actual_target_phases_and_stable_schema_content(
    tmp_path, target, backend
):
    document = event_document(str)
    report = tmp_path / "report.json"
    schema = save_contract(tmp_path, "openapi", document)
    sdk = {
        **stream_sdk(target),
        "diagnostics": "report.json",
        "strict": True,
    }
    if backend:
        sdk["python-http-client"] = backend
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    original = report.read_bytes()
    result = json.loads(original)
    generation = result["generation"]
    manifest_path = tmp_path / "sdk" / ".canon-app-sdk.json"
    manifest_bytes = manifest_path.read_bytes()
    assert json.loads(manifest_bytes)["generation"] == generation
    assert generation["generator"] == "fastapi-canon"
    assert generation["generator_version"] == __version__
    assert generation["target"] == target
    assert generation["python_http_client"] == backend
    assert generation["schema_hash_encoding"] == "canonical-json-v1"
    assert len(generation["schema_sha256"]) == 64
    assert result["version"] == 1 and result["diagnostics"] == []
    validation = result["validation"]
    assert validation["full_json_schema"] is False
    boundary = {
        "phase": "method_call" if backend else "not_performed",
        "schema_validation": bool(backend),
    }
    assert validation["parameters"] == boundary
    assert validation["request_body"] == boundary
    assert validation["events"] == {
        "phase": "iteration",
        "json_decoding": True,
        "schema_validation": bool(backend),
    }
    assert validation["http_error_bodies"] == {
        "phase": "consumer_controlled",
        "schema_validation": False,
    }
    schema.write_text(
        json.dumps(dict(reversed(list(document.items()))), indent=4), encoding="utf-8"
    )
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 0
    assert report.read_bytes() == original
    assert manifest_path.read_bytes() == manifest_bytes
    document["info"]["description"] = "Changed contract provenance"
    save_contract(tmp_path, "openapi", document)
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 1
    assert manifest_path.read_bytes() == manifest_bytes
    assert report.read_bytes() == original
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    assert (
        json.loads(report.read_bytes())["generation"]["schema_sha256"]
        != generation["schema_sha256"]
    )
    assert (
        json.loads(manifest_path.read_bytes())["generation"]
        == json.loads(report.read_bytes())["generation"]
    )
