import json
from pathlib import Path

import pytest
from examples.sse.agent_runs import app
from fastapi_canon.codegen.cli import main
from fastapi_canon.sse.codegen import (
    MANIFEST,
    ContractError,
    Reference,
    Union,
    build_ir,
    export_schema,
    generate_typescript,
    write_files,
)
from tests.fixtures.generation import run_generate, save_contract


@pytest.mark.parametrize(
    "target,backend", [("python", "httpx"), ("python", "httpx2"), ("typescript", None)]
)
def test_generation_adds_provenance_to_an_older_manifest(tmp_path, target, backend):
    save_contract(tmp_path, "openapi", export_schema(app))
    output = tmp_path / "sdk"
    write_files(output, {"stale.txt": "old"})
    handwritten = output / "handwritten.txt"
    handwritten.write_text("keep", encoding="utf-8")
    sdk = {"generator": "sse", "language": target, "output": "sdk"}
    if backend:
        sdk["python-http-client"] = backend
    older = (output / MANIFEST).read_bytes()
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 1
    assert (output / MANIFEST).read_bytes() == older
    assert run_generate(tmp_path, {"sdk": sdk}) == 0
    manifest = json.loads((output / MANIFEST).read_bytes())
    assert manifest["generation"]["target"] == target
    assert manifest["generation"]["python_http_client"] == backend
    assert manifest["files"] == sorted(
        path.relative_to(output).as_posix()
        for path in output.rglob("*")
        if path.is_file() and path.name not in {MANIFEST, "handwritten.txt"}
    )
    assert not (output / "stale.txt").exists()
    assert handwritten.read_text() == "keep"
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 0
    manifest["generation"]["generator_version"] = "0.0.1"
    (output / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    stale = (output / MANIFEST).read_bytes()
    assert run_generate(tmp_path, {"sdk": sdk}, "--check") == 1
    assert (output / MANIFEST).read_bytes() == stale


def test_ir_and_types_are_typed_and_streams_only():
    contract = build_ir(export_schema(app))
    assert {op.operation_id for op in contract.operations} == {
        "stream_run_events",
        "stream_prompt",
    }
    assert all(op.group == ("agentRuns",) for op in contract.operations)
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
    assert "AsyncIterable<Types.RunEvent>" in files["agent-runs/api.ts"]
    assert "health" not in files["client.ts"]
    assert "any" not in files["types.ts"]
    assert "unknown" not in files["types.ts"]
    assert contract.security_schemes[0].kind == "http"


def test_included_operations_limit_the_generated_streams(tmp_path):
    save_contract(tmp_path, "openapi", export_schema(app))
    sdk = {"generator": "sse", "language": "python", "output": "sdk"}
    selected = {**sdk, "include-operations": ["stream_run_events"]}
    assert run_generate(tmp_path, {"sdk": selected}) == 0
    client = (tmp_path / "sdk/agent_runs/api.py").read_text()
    assert "stream_run_events" in client and "stream_prompt" not in client
    assert run_generate(tmp_path, {"sdk": selected}, "--check") == 0
    unknown = {**sdk, "include-operations": ["missing"]}
    assert run_generate(tmp_path, {"sdk": unknown}, "--check") == 2


def test_writer_removes_only_owned_files_and_checks_stale(tmp_path):
    write_files(tmp_path, {"old/api.ts": "old"})
    (tmp_path / "handwritten.ts").write_text("keep")
    assert tmp_path / "old/api.ts" in write_files(
        tmp_path, {"new.ts": "new"}, check=True
    )
    assert (tmp_path / "old/api.ts").exists()
    write_files(tmp_path, {"new.ts": "new"})
    assert not (tmp_path / "old/api.ts").exists()
    assert (tmp_path / "handwritten.ts").read_text() == "keep"
    assert not write_files(tmp_path, {"new.ts": "new"}, check=True)


@pytest.mark.parametrize("canonical_exists", [False, True])
def test_writer_migrates_legacy_manifest_and_preserves_unowned_files(
    tmp_path, canonical_exists
):
    legacy = tmp_path / ".fastapi-streams.json"
    legacy.write_text(json.dumps({"files": ["stale.ts"]}), encoding="utf-8")
    (tmp_path / "stale.ts").write_text("old", encoding="utf-8")
    handwritten = tmp_path / "handwritten.ts"
    handwritten.write_text("keep", encoding="utf-8")
    if canonical_exists:
        (tmp_path / MANIFEST).write_text(
            json.dumps({"files": ["other.ts"]}), encoding="utf-8"
        )
        (tmp_path / "other.ts").write_text("old", encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    changed = write_files(tmp_path, {"new.ts": "new"}, check=True)
    assert legacy in changed and tmp_path / "stale.ts" in changed
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before

    write_files(tmp_path, {"new.ts": "new"})
    assert {path.name for path in tmp_path.iterdir()} == {
        MANIFEST,
        "new.ts",
        "handwritten.ts",
    }
    assert handwritten.read_text("utf-8") == "keep"
    assert not write_files(tmp_path, {"new.ts": "new"}, check=True)


def test_writer_preflights_unsafe_legacy_manifest_before_migration(tmp_path):
    legacy = tmp_path / ".fastapi-streams.json"
    content = json.dumps({"files": ["../outside.ts"]})
    legacy.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Unsafe"):
        write_files(tmp_path, {"safe.ts": "new"})
    assert legacy.read_text("utf-8") == content
    assert not (tmp_path / MANIFEST).exists()
    assert not (tmp_path / "safe.ts").exists()


def test_writer_preflights_unsafe_manifest_before_any_write(tmp_path):
    (tmp_path / MANIFEST).write_text(json.dumps({"files": ["../outside.ts"]}))
    with pytest.raises(ValueError, match="Unsafe"):
        write_files(tmp_path, {"safe.ts": "new"})
    assert not (tmp_path / "safe.ts").exists()


@pytest.mark.parametrize(
    "unsafe", ["../outside.ts", "/absolute.ts", "C:/drive.ts", "..\\outside.ts"]
)
def test_writer_rejects_unsafe_new_paths(tmp_path, unsafe):
    with pytest.raises(ValueError):
        write_files(tmp_path, {unsafe: "no"})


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
@pytest.mark.parametrize("project", ["examples/sse/agent_runs", "tests/fixtures/sse"])
def test_committed_contracts_and_clients_are_current(project):
    config = Path(__file__).parents[4] / project / "fastapi-canon.toml"
    assert main(["--config", str(config), "--check"]) == 0


@pytest.mark.parametrize("language", ["typescript", "python"])
def test_check_detects_contract_and_client_drift_without_writing(tmp_path, language):
    application = "examples.sse.agent_runs:app"
    targets = {"sdk": {"generator": "sse", "language": language, "output": "sdk"}}
    assert run_generate(tmp_path, targets, app=application) == 0
    assert run_generate(tmp_path, targets, "--check", app=application) == 0
    model = tmp_path / "sdk" / ("types.ts" if language == "typescript" else "models.py")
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
