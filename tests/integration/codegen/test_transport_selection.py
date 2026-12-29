import json
import subprocess
import sys
from pathlib import Path

import pytest

import fastapi_canon.cli as canon_cli
from fastapi_canon.codegen import ClientNameError, GenerationError
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import ConfigurationError


@pytest.mark.parametrize(
    ("language", "package", "runtime_path"),
    [("python", "projects/client", "transport"), ("typescript", ".", "src/transport")],
)
@pytest.mark.parametrize(
    ("transports", "operations"),
    [
        (["http"], {"http:projects.get"}),
        (["sse"], {"sse:projects.events"}),
        (["websocket"], {"websocket:projects.cancel"}),
        (["http", "websocket"], {"http:projects.get", "websocket:projects.cancel"}),
    ],
    ids=["http", "sse", "websocket", "mixed"],
)
def test_selected_transports_keep_the_same_entry_point_online_and_offline(
    tmp_path: Path,
    language: str,
    package: str,
    runtime_path: str,
    transports: list[str],
    operations: set[str],
) -> None:
    config = load_config(
        _project(tmp_path, language, f"transports = {json.dumps(transports)}")
    )
    (target,) = config.targets
    assert target.generator == "app-sdk"
    assert target.transports == tuple(transports)
    assert target.options == {}
    generate(config)
    root = tmp_path / "sdk" / package
    runtime = root / runtime_path
    manifest = json.loads((root / ".canon-app-sdk.json").read_bytes())
    assert set(manifest["operations"]) == operations
    for name in ("sse", "websocket"):
        assert (runtime / name).is_dir() == (name in transports)
    if "websocket" not in transports:
        (tmp_path / "contracts/openrpc.json").write_text("unselected")
    if transports == ["websocket"]:
        (tmp_path / "contracts/openapi.json").unlink()
    assert generate(config, offline=True, check=True)[1].status == "current"


def test_python_target_names_the_importable_client(tmp_path: Path) -> None:
    generate(load_config(_project(tmp_path, "python", 'transports = ["websocket"]')))
    root = tmp_path / "sdk/projects/client"
    assert "class ProjectsClient" in (root / "client.py").read_text()
    assert "ProjectsClient" in (root / "__init__.py").read_text()


def test_python_client_can_be_embedded_below_an_application(tmp_path: Path) -> None:
    generate(load_config(_project(tmp_path, "python", "")))
    root = tmp_path / "sdk/projects/client"
    source = (root / "projects/client.py").read_text()
    assert "from sdk.projects.client.transport.options import" in source
    assert "from .models import Project" in source
    assert all("from .." not in file.read_text() for file in root.rglob("*.py"))
    program = """
import asyncio
from sdk.projects import client
from sdk.projects.client import ProjectsClient

assert "WebSocketProjectMissingError" in client.projects.__all__
assert "ProjectsCancelParams" in client.projects.__all__
assert "RequestOptions" in client.__all__
assert len(client.__all__) == len(set(client.__all__))
assert all(hasattr(client, name) for name in client.__all__)

async def run():
    async with ProjectsClient("http://example.test") as api:
        assert callable(api.projects.get)
        assert callable(api.projects.events)
        assert callable(api.projects.cancel)

asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_typescript_target_names_the_client_interface_and_package(
    tmp_path: Path,
) -> None:
    generate(load_config(_project(tmp_path, "typescript", 'transports = ["sse"]')))
    root = tmp_path / "sdk"
    assert (
        json.loads((root / "package.json").read_bytes())["name"] == "@example/projects"
    )
    assert "type ProjectsClient" in (root / "src/index.ts").read_text()
    assert (
        "createClient(config: ClientOptions): ProjectsClient"
        in (root / "src/client.ts").read_text()
    )


@pytest.mark.parametrize(
    ("language", "package"), [("python", "projects/client"), ("typescript", ".")]
)
def test_webrtc_sessions_generate_from_their_own_saved_contract(
    tmp_path: Path,
    language: str,
    package: str,
) -> None:
    config = load_config(
        _project(
            tmp_path,
            language,
            'transports = ["webrtc"]',
            app="tests.fixtures.app_sdk_webrtc:app",
        )
    )
    generate(config)
    manifest = json.loads(
        (tmp_path / "sdk" / package / ".canon-app-sdk.json").read_bytes()
    )
    assert set(manifest["operations"]) == {
        "webrtc:cameras.watch",
        "webrtc:sessions.video",
        "webrtc:cameras.listen",
        "webrtc:cameras.upload",
        "webrtc:cameras.talk",
    }
    (tmp_path / "contracts/openapi.json").unlink()
    assert generate(config, offline=True, check=True)[1].status == "current"


def test_target_exposes_typed_filters_and_renames(tmp_path: Path) -> None:
    config = load_config(
        _project(
            tmp_path,
            "typescript",
            """
transports = ["http"]
include-tags = ["projects"]
include-operations = ["projects.get"]
operation-names = {"http:projects.get" = "catalog.byId"}
model-names = {"Project" = "PublicProject"}
""",
        )
    )
    (target,) = config.targets
    assert target.package_name == "@example/projects"
    assert target.include_tags == ("projects",)
    assert target.include_operations == ("projects.get",)
    assert target.operation_names == {"http:projects.get": "catalog.byId"}
    assert target.model_names == {"Project": "PublicProject"}
    assert target.options == {}
    generate(config)
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    assert manifest["operations"]["http:projects.get"]["client"] == "catalog.byId"
    types = (tmp_path / "sdk/src/catalog/models.ts").read_text()
    assert "PublicProject" in types
    assert "ProjectEvent" not in types


@pytest.mark.parametrize(
    ("language", "setting", "message"),
    [
        ("python", 'transports = ["rtc"]', "rtc"),
        ("python", "transports = []", "transports"),
        ("typescript", 'transports = ["http", "http"]', "transports"),
        ("typescript", 'transports = ["socket"]', "socket"),
        ("typescript", 'transports = "sse"', "transports"),
        (
            "typescript",
            'transports = ["sse"]\ninclude-operations = ["projects.get"]',
            "excluded",
        ),
        ("python", 'transports = ["http"]\nbindings = ["x:y"]', "bindings"),
        (
            "python",
            'transports = ["websocket"]\ninclude-tags = ["projects"]',
            "include-tags",
        ),
    ],
)
def test_invalid_transport_settings_do_not_write_files(
    tmp_path: Path,
    language: str,
    setting: str,
    message: str,
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        generate(load_config(_project(tmp_path, language, setting)))
    assert not (tmp_path / "sdk").exists()
    assert not (tmp_path / "contracts").exists()


def test_selection_preserves_http_response_validation(tmp_path: Path) -> None:
    config = load_config(_project(tmp_path, "python", 'transports = ["http"]'))
    config.contracts.mkdir()
    document = {
        "openapi": "3.1.0",
        "info": {"title": "SDK test", "version": "1"},
        "paths": {"/ping": {"get": {"operationId": "ping"}}},
    }
    (config.contracts / "openapi.json").write_text(json.dumps(document))
    with pytest.raises(GenerationError, match="Declare at least one HTTP response"):
        generate(config, offline=True)
    assert not (tmp_path / "sdk").exists()


def test_python_target_embeds_custom_socket_bindings(tmp_path: Path) -> None:
    config = load_config(
        _project(
            tmp_path,
            "python",
            'transports = ["websocket"]\nbindings = ["examples.websockets.socket_protocol.calc_binding:BINDING"]',
            app="examples.websockets.socket_protocol.calculator:app",
        )
    )
    generate(config)
    root = tmp_path / "sdk/projects/client/transport/websocket"
    assert "class CalcSession" in (root / "bindings/calc.py").read_text()
    assert "CalcSession" in (root / "namespaces/calculator.py").read_text()
    assert generate(config, offline=True, check=True)[1].status == "current"


def test_only_websocket_targets_reserve_connection_types(tmp_path: Path) -> None:
    path = _project(
        tmp_path,
        "typescript",
        'transports = ["http"]\nmodel-names = {Project = "Endpoint"}',
    )
    generate(load_config(path))
    assert (
        "export type Endpoint" in (tmp_path / "sdk/src/projects/models.ts").read_text()
    )
    path.write_text(path.read_text().replace('["http"]', '["http", "websocket"]'))
    with pytest.raises(ClientNameError, match="Endpoint"):
        generate(load_config(path))


def test_explicit_transport_needs_its_own_contract(tmp_path: Path) -> None:
    config = load_config(_project(tmp_path, "typescript", 'transports = ["websocket"]'))
    with pytest.raises(GenerationError, match="openrpc"):
        generate(config, offline=True)


@pytest.mark.parametrize(
    "name",
    ["Project", "ClientOptions", "ApiError", "Root", "AsyncDisposable", "interface"],
)
def test_typescript_client_name_cannot_hide_imports_or_exports(
    tmp_path: Path, name: str
) -> None:
    path = _project(tmp_path, "typescript", 'transports = ["http"]')
    path.write_text(path.read_text().replace("ProjectsClient", name))
    with pytest.raises(ClientNameError, match=name):
        generate(load_config(path))
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize(
    "name",
    ["RequestOptions", "RunEventType", "StreamPromptErrorBody", "StreamPromptParams"],
)
def test_typescript_client_name_cannot_hide_event_exports(
    tmp_path: Path, name: str
) -> None:
    path = _project(
        tmp_path,
        "typescript",
        'transports = ["sse"]',
        app="examples.sse.agent_runs:app",
    )
    path.write_text(path.read_text().replace("ProjectsClient", name))
    with pytest.raises(ClientNameError, match=name):
        generate(load_config(path))
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize(
    ("generator", "transport"), [("sse", "sse"), ("websockets", "websocket")]
)
def test_retired_generators_point_to_transport_selection(
    tmp_path: Path, generator: str, transport: str
) -> None:
    path = _project(tmp_path, "python", f'generator = "{generator}"')
    with pytest.raises(ConfigurationError) as caught:
        load_config(path)
    assert f'transports = ["{transport}"]' in str(caught.value)
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('include-tags = ["missing"]', "Unknown include-tags: missing"),
        (
            'operation-names = {"http:missing" = "catalog.list"}',
            "Unknown operation-names: http:missing",
        ),
    ],
)
def test_unknown_names_keep_the_configuration_key(
    tmp_path: Path, setting: str, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        generate(load_config(_project(tmp_path, "typescript", setting)))
    assert not (tmp_path / "sdk").exists()


def _project(
    root: Path,
    language: str,
    options: str,
    *,
    app: str = "examples.canonical_errors.app:create_app",
) -> Path:
    config = root / "fastapi-canon.toml"
    package = (
        'output = "."\npackage = "sdk.projects.client"'
        if language == "python"
        else 'output = "sdk"\npackage-name = "@example/projects"'
    )
    config.write_text(
        f'[codegen]\nversion = 2\napp = "{app}"\n'
        f'[codegen.targets.sdk]\nlanguage = "{language}"\n'
        f'client-name = "ProjectsClient"\n{package}\n{options}\n',
        encoding="utf-8",
    )
    return config


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_generate_rejects_flattened_route_key_collisions(
    tmp_path: Path,
    language: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "colliding_routes.py").write_text(
        """from fastapi import FastAPI
from fastapi_canon import WebSocket, public, Composition, Feature, Router

task = Router(requires=public, namespace="task")
task_list = Router(requires=public, namespace="task_list")

@task.ws.method()
async def list_items() -> str:
    return "one"

@task_list.ws.method()
async def items() -> str:
    return "two"

def create() -> FastAPI:
    return Composition(websocket=WebSocket(requires=public), features=[Feature(name="catalog", routers=[task, task_list])]).build(FastAPI())
""",
        encoding="utf-8",
    )
    path = _project(
        tmp_path, language, 'transports = ["websocket"]', app="colliding_routes:create"
    )
    result = canon_cli.main(["generate", "--config", str(path)])
    error = capsys.readouterr().err
    assert result == 2, error
    assert "task.list_items" in error and "task_list.items" in error
    assert ("TASK_LIST_ITEMS" if language == "python" else "taskListItems") in error
    assert not (tmp_path / "sdk").exists()
    assert not (tmp_path / "contracts").exists()


@pytest.mark.parametrize(
    "selection",
    ['include-tags = ["projects"]', 'include-operations = ["projects.get"]'],
)
@pytest.mark.parametrize("language", ["typescript", "python"])
def test_filtered_models_do_not_depend_on_an_explicit_transport_list(
    tmp_path: Path, language: str, selection: str
) -> None:
    config = load_config(_project(tmp_path, language, selection))
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    contract = json.loads(path.read_bytes())
    contract["components"]["schemas"]["PrivateLedger"] = {
        "type": "object",
        "properties": {"balance": {"type": "number"}},
    }
    contract["paths"]["/ledger"] = {
        "get": {
            "tags": ["ledger"],
            "operationId": "ledger.get",
            "responses": {
                "200": {
                    "description": "Ledger",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/PrivateLedger"}
                        }
                    },
                }
            },
        }
    }
    path.write_text(json.dumps(contract))
    assert generate(config, offline=True, check=True)[1].status == "current"


@pytest.mark.parametrize("language", ["typescript", "python"])
@pytest.mark.parametrize("transports", ['["http"]', '["http", "sse"]'])
def test_invalid_openapi_is_rejected_independently_of_streams(
    tmp_path: Path, language: str, transports: str
) -> None:
    config = load_config(_project(tmp_path, language, f"transports = {transports}"))
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    document = json.loads(path.read_bytes())
    document["info"]["title"] = 42
    path.write_text(json.dumps(document))
    with pytest.raises(GenerationError, match=r"Invalid OpenAPI.*info.title"):
        generate(config, offline=True)


@pytest.mark.parametrize("version", ["3.0.3", "3.1.1", "3.2.0"])
def test_http_sdk_validates_its_openapi_version_offline(
    tmp_path: Path, version: str
) -> None:
    config = load_config(_project(tmp_path, "python", 'transports = ["http"]'))
    config.contracts.mkdir()
    path = config.contracts / "openapi.json"
    contract = {
        "openapi": version,
        "info": {"title": "Status", "version": "1"},
        "paths": {
            "/ping": {
                "get": {
                    "operationId": "ping",
                    "responses": {"204": {"description": "OK"}},
                }
            }
        },
    }
    path.write_text(json.dumps(contract))
    generate(config, offline=True)
    assert generate(config, offline=True, check=True)[1].status == "current"
    del contract["info"]
    path.write_text(json.dumps(contract))
    with pytest.raises(GenerationError, match=r"Invalid OpenAPI.*info"):
        generate(config, offline=True)


@pytest.mark.parametrize("transport", ["sse", "http"])
@pytest.mark.parametrize(
    ("schema", "match"),
    [
        ({"type": "string", "pattern": "["}, "Invalid JSON Schema"),
        ({"$ref": "elsewhere.json#/Item"}, "Only local OpenAPI references"),
    ],
)
def test_sdk_validates_references_and_schemas_before_transport_selection(
    tmp_path: Path, transport: str, schema: dict[str, str], match: str
) -> None:
    config = load_config(_project(tmp_path, "python", f'transports = ["{transport}"]'))
    generate(config)
    path = tmp_path / "contracts/openapi.json"
    contract = json.loads(path.read_bytes())
    contract["components"]["schemas"]["Project"] = schema
    path.write_text(json.dumps(contract))
    with pytest.raises(GenerationError, match=match):
        generate(config, offline=True)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("[]", "OpenAPI document object"),
        ('{"openapi":"2.0.0"}', "Unsupported OpenAPI version"),
    ],
)
def test_malformed_offline_contract_cannot_write_sdk(
    tmp_path: Path, payload: str, message: str
) -> None:
    config = load_config(_project(tmp_path, "typescript", 'transports = ["http"]'))
    config.contracts.mkdir()
    (config.contracts / "openapi.json").write_text(payload)
    with pytest.raises(GenerationError, match=message):
        generate(config, offline=True)
    assert not (tmp_path / "sdk").exists()
