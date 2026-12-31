import json
from pathlib import Path

import pytest

from fastapi_canon.codegen.cli import main
from fastapi_canon.codegen.openapi import ContractError, Reference, Union, export_schema
from fastapi_canon.sse.codegen import build_ir, generate_typescript
from tests.fixtures.generation import run_generate, save_contract, stream_sdk
from tests.fixtures.sse.agent_runs import app


@pytest.mark.parametrize(
    "target,backend", [("python", "httpx"), ("python", "httpx2"), ("typescript", None)]
)
def test_generation_adds_provenance_to_an_older_manifest(tmp_path, target, backend):
    save_contract(tmp_path, "openapi", export_schema(app))
    output = tmp_path / "sdk"
    output.mkdir()
    legacy = output / ".fastapi-canon-sse.json"
    legacy.write_text(json.dumps({"files": ["stale.txt"]}), encoding="utf-8")
    (output / "stale.txt").write_text("old", encoding="utf-8")
    handwritten = output / "handwritten.txt"
    handwritten.write_text("keep", encoding="utf-8")
    sdk = stream_sdk(target)
    if backend:
        sdk["python-http-client"] = backend
    older = legacy.read_bytes()
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 1
    assert legacy.read_bytes() == older
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    assert not legacy.exists()
    current = output / ".canon-app-sdk.json"
    manifest = json.loads(current.read_bytes())
    assert manifest["generation"]["target"] == target
    assert manifest["generation"]["python_http_client"] == backend
    assert manifest["files"] == sorted(
        path.relative_to(tmp_path if backend else output).as_posix()
        for path in output.rglob("*")
        if path.is_file() and path.name != "handwritten.txt"
    )
    assert not (output / "stale.txt").exists()
    assert handwritten.read_text() == "keep"
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 0
    manifest["generation"]["generator_version"] = "0.0.1"
    current.write_text(json.dumps(manifest), encoding="utf-8")
    stale = current.read_bytes()
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 1
    assert current.read_bytes() == stale


def test_ir_and_types_are_typed_and_streams_only():
    contract = build_ir(export_schema(app))
    assert {op.operation_id for op in contract.operations} == {
        "stream_run_events",
        "stream_prompt",
    }
    assert all(op.namespace == () for op in contract.operations)
    event = next(
        declaration
        for declaration in contract.declarations
        if declaration.name == "RunEvent"
    )
    assert isinstance(event.type, Union)
    assert event.type.discriminator == "type"
    assert all(isinstance(member, Reference) for member in event.type.members)
    files = generate_typescript(contract)
    assert files == generate_typescript(build_ir(export_schema(app)))
    assert '"token.delta"' in files["types.ts"]
    assert "AsyncIterable<Types.RunEvent>" in files["_root/api.ts"]
    assert "health" not in files["client.ts"]
    assert "any" not in files["types.ts"]
    assert "unknown" not in files["types.ts"]
    assert contract.security_schemes[0].kind == "http"


def test_included_operations_limit_the_generated_streams(tmp_path):
    save_contract(tmp_path, "openapi", export_schema(app))
    sdk = stream_sdk("python")
    selected = {**sdk, "include-operations": ["stream_run_events"]}
    assert run_generate(tmp_path, {"sdk": selected}) == 0
    client = (tmp_path / "sdk/operations.py").read_text()
    assert "stream_run_events" in client and "stream_prompt" not in client
    assert run_generate(tmp_path, {"sdk": selected}, "--check") == 0
    unknown = {**sdk, "include-operations": ["missing"]}
    assert run_generate(tmp_path, {"sdk": unknown}, "--check") == 2


def test_generator_rejects_untyped_streams_and_name_collisions():
    document = export_schema(app)
    operation = document["paths"]["/v1/runs/{run_id}/events"]["get"]
    operation["x-canon-stream"]["businessItemSchema"] = {}
    with pytest.raises(ContractError, match="contentSchema"):
        build_ir(document)
    document = export_schema(app)
    document["paths"]["/v1/runs/{run_id}/events"]["post"]["operationId"] = (
        "stream_run_events"
    )
    with pytest.raises(ContractError, match="duplicate"):
        build_ir(document)


@pytest.mark.snapshot
@pytest.mark.parametrize(
    "project", ["tests/fixtures/sse/agent_runs", "tests/fixtures/sse"]
)
def test_committed_contracts_and_clients_are_current(project):
    config = Path(__file__).parents[4] / project / "fastapi-canon.toml"
    assert main(["--config", str(config), "--check"]) == 0


@pytest.mark.parametrize("language", ["typescript", "python"])
def test_check_detects_contract_and_client_drift_without_writing(tmp_path, language):
    application = "tests.fixtures.sse.agent_runs:app"
    targets = {"sdk": stream_sdk(language)}
    assert run_generate(tmp_path, targets, app=application) == 0
    assert run_generate(tmp_path, targets, "--check", app=application) == 0
    model = (
        tmp_path
        / "sdk"
        / ("src/models.ts" if language == "typescript" else "models.py")
    )
    model.write_text("stale")
    assert run_generate(tmp_path, targets, "--check", app=application) == 1
    assert model.read_text() == "stale"
    assert run_generate(tmp_path, targets, app=application) == 0
    contract = tmp_path / "contracts/openapi.json"
    document = json.loads(contract.read_text())
    document["info"]["title"] = "old title"
    contract.write_text(json.dumps(document))
    before = contract.read_bytes()
    assert run_generate(tmp_path, targets, "--check", app=application) == 1
    assert contract.read_bytes() == before
