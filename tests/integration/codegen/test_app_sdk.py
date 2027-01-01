import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

from fastapi_canon import export_contracts
from fastapi_canon.codegen import (
    ClientNameError,
    GeneratedOutputError,
    GenerationError,
    UnsupportedContractError,
)
from fastapi_canon.codegen.cli import main
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import ConfigurationError
from tests.fixtures.app_sdk_bindings import app as rooms
from tests.fixtures.app_sdk_empty import app as jobs, received
from tests.fixtures.app_sdk_fields import app as projects
from tests.fixtures.app_sdk_ids import app as tasks
from tests.fixtures.app_sdk_inputs import app as input_app
from tests.fixtures.app_sdk_problems import app as problem_app
from tests.fixtures.app_sdk_query import app as catalog
from tests.fixtures.app_sdk_sessions import app as sessions
from tests.fixtures.app_sdk_sockets import app as sockets, mixed
from tests.fixtures.app_sdk_variables import app as variables
from tests.fixtures.app_sdk_webrtc import app as video_app
from tests.fixtures.http_downloads import app as recordings
from tests.fixtures.http_retries import app as retry_app
from tests.fixtures.http_statuses import app as reports
from tests.fixtures.projects.app import create_app
from tests.fixtures.server import serve
from tests.fixtures.socket_apps.generated_clients.automation import app as automation

_ROOT = Path(__file__).parents[3]
_STRING = {"type": "string"}


@pytest.mark.parametrize("filename", ["package.json", "tsconfig.json"])
def test_sdk_preflight_preserves_existing_project(
    tmp_path: Path, filename: str
) -> None:
    config = _project(tmp_path)
    output = tmp_path / "sdk"
    output.mkdir()
    existing = output / filename
    existing.write_text('{"scripts":{"dev":"vite"}}', encoding="utf-8")
    with pytest.raises(GeneratedOutputError, match="not owned") as failure:
        generate(load_config(config))
    assert str(existing) in str(failure.value)
    assert existing.read_text(encoding="utf-8") == '{"scripts":{"dev":"vite"}}'
    assert list(output.iterdir()) == [existing]
    assert not list((tmp_path / "contracts").iterdir())


def test_typescript_sdk_exposes_selected_features(tmp_path: Path) -> None:
    package = _selected_features(tmp_path, "typescript")
    exports = json.loads((package / "package.json").read_bytes())["exports"]
    assert set(exports) == {".", "./records", "./projects"}
    assert exports["./records"]["types"] == "./dist/records/index.d.ts"
    client = (package / "src/records/client.ts").read_text()
    assert 'from "../context.ts"' in client
    assert 'import type { Project } from "./models.ts"' in client
    _build(tmp_path, "filtered-problems.ts")
    compiled = (package / "dist/records/client.js").read_text()
    assert 'from "../context.js"' in compiled


def test_typescript_model_imports_do_not_shadow_the_client_base(tmp_path: Path) -> None:
    config = _project(tmp_path, 'model-names = { Project = "Resource" }')
    generate(load_config(config))
    source = (tmp_path / "sdk/src/projects/client.ts").read_text()
    assert "Resource as ResourceModel" in source
    assert "Promise<ResourceModel>" in source
    _build(tmp_path)


def test_python_sdk_exposes_selected_features(tmp_path: Path) -> None:
    package = _selected_features(tmp_path, "python")
    feature = package / "records"
    assert {file.name for file in feature.iterdir()} == {
        "__init__.py",
        "client.py",
        "errors.py",
        "models.py",
    }


def _selected_features(tmp_path: Path, language: str) -> Path:
    config = _project(
        tmp_path, 'include-tags = ["projects"]\ninclude-operations = ["projects.get"]'
    )
    text = config.read_text(encoding="utf-8")
    if language == "python":
        text = text.replace(
            'package-name="@example/api"', 'language="python"\npackage="example_api"'
        )
    config.write_text(text + '"http:projects.get" = "records.find"\n', encoding="utf-8")
    generate(load_config(config))
    package = "sdk/example_api" if language == "python" else "sdk"
    manifest = json.loads((tmp_path / package / ".canon-app-sdk.json").read_bytes())
    assert manifest["operations"] == {
        "http:projects.get": {
            "client": "records.find",
            "route": "GET /projects/{project_id}",
        },
        "websocket:projects.cancel": {"client": "projects.cancel"},
    }
    return tmp_path / package


@pytest.mark.parametrize(
    ("language", "export"),
    [("python", "GetErrors"), ("typescript", "ProjectsGetProblem")],
)
def test_operation_exports_cannot_shadow_models(
    tmp_path: Path, language: str, export: str
) -> None:
    config = _project(tmp_path, f'model-names = {{ Project = "{export}" }}')
    if language == "python":
        config.write_text(
            config.read_text().replace(
                'package-name="@example/api"',
                'language="python"\npackage="example_api"',
            )
        )
    with pytest.raises(ClientNameError, match=export):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


def test_problem_names_must_distinguish_flat_and_nested_operations(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text() + '"websocket:projects.cancel" = "projectsGet"\n'
    )
    with pytest.raises(ClientNameError, match=r"ProjectsGet.*operation-names"):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


async def test_typescript_operation_problems_from_saved_contracts(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_problems:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    _build(tmp_path, "problems-consumer.ts")
    async with asyncio.timeout(30), serve(problem_app) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "problems.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


async def test_typescript_problems_locate_rejected_inputs(tmp_path: Path) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_inputs:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path, "inputs-consumer.ts")
    async with asyncio.timeout(30), serve(input_app) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "inputs.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


async def test_typescript_converts_only_declared_fields_across_transports(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_fields:app",
        )
        + '"websocket:projects.mirror" = "projects.member_tools.mirror_info"\n',
        encoding="utf-8",
    )
    generate(load_config(config))
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    assert (
        manifest["operations"]["websocket:projects.mirror"]["client"]
        == "projects.memberTools.mirrorInfo"
    )
    _build(tmp_path, "fields-consumer.ts")
    async with asyncio.timeout(30), serve(projects) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "fields.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


async def test_offline_sdk_preserves_newtype_ids(tmp_path: Path) -> None:
    config = _project(tmp_path)
    for kind, document in export_contracts(tasks).documents.items():
        (tmp_path / f"contracts/{kind}.json").write_text(json.dumps(document))
    generate(load_config(config), offline=True)
    _build(tmp_path, "ids-consumer.ts")
    async with asyncio.timeout(30), serve(tasks) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "ids.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


def test_websocket_only_sdk_exports_ids_from_inline_results(tmp_path: Path) -> None:
    config = _project(tmp_path, 'transports = ["websocket"]')
    config.write_text(
        config.read_text().replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_ids:only",
        )
    )
    generate(load_config(config))
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    _build(tmp_path, "socket-ids-consumer.ts")


def test_generate_warns_when_ids_cannot_be_distinguished(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _project(tmp_path)
    args = ["--config", str(config), "--app", "tests.fixtures.app_sdk_ids:ambiguous"]
    with pytest.warns(UserWarning, match="inline WebSocket tuples"):
        assert main(args) == 0
    output = capsys.readouterr()
    assert "TaskId in collapsed unions" in output.out
    assert "TeamKey in dictionary keys" in output.out


@pytest.mark.parametrize(
    ("name", "error"),
    [
        pytest.param("Link", ClientNameError, id="model"),
        pytest.param("WebSocketOptions", ClientNameError, id="runtime"),
        pytest.param("Promise", ClientNameError, id="return-type"),
        pytest.param("TeamKey", UnsupportedContractError, id="inconsistent"),
    ],
)
def test_websocket_ids_cannot_shadow_other_exports(
    tmp_path: Path, name: str, error: type[GenerationError]
) -> None:
    config = _project(tmp_path)
    contracts = export_contracts(tasks)
    assert contracts.openrpc is not None
    method = next(
        m for m in contracts.openrpc["methods"] if m["name"] == "tasks.select"
    )
    method["result"]["schema"]["x-canon-brand"] = name
    for kind, document in contracts.documents.items():
        (tmp_path / f"contracts/{kind}.json").write_text(json.dumps(document))
    with pytest.raises(error, match=name):
        generate(load_config(config), offline=True)


def test_shared_models_cannot_disagree_on_identifier_types(tmp_path: Path) -> None:
    config = _project(tmp_path)
    contracts = export_contracts(tasks)
    assert contracts.openrpc is not None
    user = contracts.openrpc["components"]["schemas"]["User"]
    user["properties"]["id"]["x-canon-brand"] = "TaskId"
    for kind, document in contracts.documents.items():
        (tmp_path / f"contracts/{kind}.json").write_text(json.dumps(document))
    with pytest.raises(UnsupportedContractError, match=r"Incompatible OpenRPC.*User"):
        generate(load_config(config), offline=True)


def test_closed_socket_input_cannot_replace_an_http_model(tmp_path: Path) -> None:
    config = _project(tmp_path)
    contracts = export_contracts(tasks)
    assert contracts.openapi is not None
    assert contracts.openrpc is not None
    contracts.openrpc["components"]["schemas"]["Link"]["additionalProperties"] = False
    contracts.openapi["components"]["schemas"]["LinkInput"] = {"type": "string"}
    for kind, document in contracts.documents.items():
        (tmp_path / f"contracts/{kind}.json").write_text(json.dumps(document))
    with pytest.raises(ClientNameError, match="LinkInput"):
        generate(load_config(config), offline=True)


@pytest.mark.parametrize(
    ("brand", "kind", "error"),
    [
        pytest.param("Echo", "integer", ClientNameError, id="model"),
        pytest.param("ApiClient", "integer", ClientNameError, id="client"),
        pytest.param("HttpError", "integer", ClientNameError, id="runtime"),
        pytest.param("bad-name", "integer", ClientNameError, id="identifier"),
        pytest.param("Record", "integer", ClientNameError, id="builtin"),
        pytest.param("ItemId", "boolean", UnsupportedContractError, id="unsupported"),
        pytest.param("ItemId", "string", UnsupportedContractError, id="inconsistent"),
    ],
)
def test_offline_sdk_rejects_ambiguous_brands(
    tmp_path: Path, brand: str, kind: str, error: type[GenerationError]
) -> None:
    config = _project(tmp_path, 'client-name = "ApiClient"')
    document = _http_contract()
    fields = document["components"]["schemas"]["Echo"]["properties"]
    fields["first"] = {"type": "integer", "x-canon-brand": "ItemId"}
    fields["second"] = {"type": kind, "x-canon-brand": brand}
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(document))
    with pytest.raises(error, match=brand):
        generate(load_config(config), offline=True)


def test_recursive_fields_union_variants_and_form_media_round_trip(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    document = _http_contract()
    schemas = document["components"]["schemas"]
    node = {"$ref": "#/components/schemas/Tree"}
    first = {
        "type": "object",
        "properties": {"first_id": _STRING},
        "required": ["first_id"],
    }
    second = {
        "type": "object",
        "properties": {"second_id": _STRING},
        "required": ["second_id"],
    }
    schemas["Tree"] = {
        "type": "object",
        "properties": {
            "node_id": {"type": "integer"},
            "child_nodes": {"type": "array", "items": node},
            "branch_data": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "event_kind": {"const": "typed"},
                            "event_data": node,
                        },
                        "required": ["event_kind", "event_data"],
                    },
                    {
                        "type": "object",
                        "properties": {
                            "event_kind": {"const": "free"},
                            "event_data": {
                                "type": "object",
                                "additionalProperties": True,
                            },
                        },
                        "required": ["event_kind", "event_data"],
                    },
                ],
            },
            "nested": {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "inner_value": {"anyOf": [variant, {"type": "null"}]},
                        },
                        "required": ["inner_value"],
                    }
                    for variant in (first, second)
                ]
            },
            "collection": {
                "anyOf": [
                    {"type": "array", "items": variant} for variant in (first, second)
                ],
            },
            "by_key": {
                "oneOf": [
                    {"type": "object", "additionalProperties": variant}
                    for variant in (first, second)
                ]
            },
            "pair": {
                "oneOf": [
                    {
                        "type": "array",
                        "prefixItems": [_STRING, variant],
                        "items": False,
                        "minItems": 2,
                    }
                    for variant in (first, second)
                ]
            },
            "node_pair": {
                "type": "array",
                "prefixItems": [node, {"type": "object"}],
                "items": False,
                "minItems": 2,
            },
            "extra_value": {
                "allOf": [
                    {"properties": {"asset_key": _STRING}},
                    {"properties": {"display-id": _STRING}},
                ]
            },
        },
        "required": ["node_id"],
    }
    form = {
        "type": "object",
        "required": ["upload_file", "item_count"],
        "properties": {
            "upload_file": {"type": "string", "format": "binary"},
            "item_count": {"type": "integer"},
        },
    }
    document["paths"]["/tree"] = {
        "post": {
            "operationId": "wire.tree",
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": node},
                    "multipart/form-data": {"schema": {"oneOf": [first, form]}},
                    "application/x-www-form-urlencoded": {
                        "schema": {
                            "type": "object",
                            "properties": {"item_count": {"type": "integer"}},
                        }
                    },
                },
            },
            "responses": {
                "200": {
                    "description": "tree",
                    "content": {"application/json": {"schema": node}},
                }
            },
        }
    }
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(document))
    generate(load_config(config), offline=True)
    _build(tmp_path)
    runtime = _node(tmp_path, "tree.mjs")
    assert runtime.returncode == 0, runtime.stderr


def test_http_retries_from_offline_openapi(tmp_path: Path) -> None:
    config = _project(tmp_path)
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(retry_app.openapi()))
    generate(load_config(config), offline=True)
    _build(tmp_path)
    runtime = _node(tmp_path, "http-retries.mjs")
    assert runtime.returncode == 0, runtime.stderr


def test_downloads_stream_before_the_server_finishes(tmp_path: Path) -> None:
    config = _project(tmp_path)
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(recordings.openapi()))
    generate(load_config(config), offline=True)
    _build(tmp_path, "downloads-consumer.ts")
    runtime = _node(tmp_path, "downloads.mjs")
    assert runtime.returncode == 0, runtime.stderr


def test_http_sdk_executes_documented_wire_formats(tmp_path: Path) -> None:
    config = _project(tmp_path)
    document = _http_contract()
    document["paths"]["/path/{item_id}"]["get"]["parameters"].extend(
        {"name": name, "in": "query", "schema": _STRING}
        for name in ("__proto__", "to_string")
    )
    document["components"]["schemas"]["Echo"]["properties"]["coordinates"] = {
        "type": ["object", "null"],
        "properties": {"point_x_y": _STRING},
        "required": ["point_x_y"],
    }
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(document))
    assert generate(load_config(config), offline=True)[1].status == "updated"
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    assert "src/wire/client.ts" in manifest["files"]
    assert "src/wire/index.ts" in manifest["files"]
    _build(tmp_path, "http-consumer.ts")
    runtime = _node(tmp_path, "http.mjs")
    assert runtime.returncode == 0, runtime.stderr


@pytest.mark.parametrize("script", ["renewal.mjs", "timeouts.mjs"])
def test_http_calls_wait_for_renewals_and_respect_limits(
    tmp_path: Path, script: str
) -> None:
    config = _project(tmp_path)
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(_http_contract()))
    generate(load_config(config), offline=True)
    _build(tmp_path)
    runtime = _node(tmp_path, script)
    assert runtime.returncode == 0, runtime.stdout + runtime.stderr


@pytest.mark.asyncio
async def test_application_sdk_combines_live_transports_and_owns_their_lifetime(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path,
        'include-tags = ["projects"]\n'
        'model-names = {ProjectEvent = "EventPayload", ProjectsCancelParams = "CancelPayload"}',
    )
    assert generate(load_config(config))[1].status == "updated"
    openapi = tmp_path / "contracts/openapi.json"
    contract = json.loads(openapi.read_bytes())
    contract["paths"]["/projects/{project_id}/events"]["get"]["parameters"].append(
        {"name": "X-Stream-Tag", "in": "header", "required": True, "schema": _STRING}
    )
    project = contract["paths"]["/projects/{project_id}"]["get"]
    project["parameters"].append(
        {"name": "include_members", "in": "query", "schema": {"type": "boolean"}}
    )
    project["responses"]["400"] = {
        "description": "Bad request",
        "content": {
            "application/problem+json": {
                "schema": {"$ref": "#/components/schemas/Problem"}
            }
        },
    }
    stream = contract["paths"]["/projects/{project_id}/events"]["get"]
    content = stream["responses"]["200"]["content"]
    content["text/event-stream; charset=utf-8"] = content.pop("text/event-stream")
    stream["parameters"].append(
        {
            "name": "tags",
            "in": "query",
            "explode": False,
            "schema": {"type": "array", "items": _STRING},
        }
    )
    contract["components"]["schemas"]["Wrapper"] = {
        "type": "object",
        "properties": {"event": contract["components"]["schemas"]["ProjectEvent"]},
    }
    stream["x-canon-stream"]["businessItemSchema"]["properties"]["data"][
        "contentSchema"
    ] = {"$ref": "#/components/schemas/Wrapper/properties/event"}
    contract["paths"]["/start/{project_id}"] = {
        "post": {
            **contract["paths"]["/projects/{project_id}/events"]["get"],
            "operationId": "projects.start",
        }
    }
    contract["paths"]["/internal/{project_id}"] = {
        "get": {**stream, "tags": ["private"], "operationId": "projects.internal"}
    }
    openapi.write_text(json.dumps(contract), encoding="utf-8")
    generate(load_config(config), offline=True)
    _build(tmp_path, "app-consumer.ts")
    app = create_app()
    started: list[int] = []

    @app.post("/start/{project_id}")
    async def start(project_id: int) -> RedirectResponse:
        started.append(project_id)
        return RedirectResponse(f"/projects/{project_id}/events", status_code=303)

    app.add_middleware(_authenticated)
    async with asyncio.timeout(30), serve(app) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "application.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr
    assert started == [1]
    (tmp_path / "contracts/openrpc.json").unlink()
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            ', ProjectsCancelParams = "CancelPayload"', ""
        ),
        encoding="utf-8",
    )
    handwritten = tmp_path / "sdk/notes.txt"
    handwritten.write_text("keep", encoding="utf-8")
    assert generate(load_config(config), offline=True, check=True)[1].status == "drift"
    generate(load_config(config), offline=True)
    assert not (tmp_path / "sdk/src/transport/websocket").exists()
    assert handwritten.read_text(encoding="utf-8") == "keep"


@pytest.mark.asyncio
async def test_http_statuses_share_the_blank_problem_type(tmp_path: Path) -> None:
    config = _project(tmp_path)
    text = config.read_text(encoding="utf-8")
    source = "tests.fixtures.projects.app:create_app"
    config.write_text(
        text.replace(source, "tests.fixtures.http_statuses:app"), encoding="utf-8"
    )
    generate(load_config(config))
    _build(tmp_path)
    async with asyncio.timeout(30), serve(reports) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "statuses.mjs", base.replace("ws://", "http://")
        )
    assert runtime.returncode == 0, runtime.stderr


@pytest.mark.asyncio
async def test_null_results_are_void_on_every_transport(tmp_path: Path) -> None:
    config = _project(tmp_path)
    source = "tests.fixtures.projects.app:create_app"
    config.write_text(
        config.read_text("utf-8").replace(source, "tests.fixtures.app_sdk_empty:app"),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path, "empty-consumer.ts")
    received.clear()
    async with asyncio.timeout(30), serve(jobs) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "empty.mjs", base.replace("ws://", "http://")
        )
    assert runtime.returncode == 0, runtime.stderr
    assert received == ["start", "bytes", "resume", "cancel", "stop"]


@pytest.mark.asyncio
async def test_query_options_share_inputs_signals_and_errors_with_the_sdk(
    tmp_path: Path,
) -> None:
    generate(load_config(_query_project(tmp_path)))
    options = (tmp_path / "sdk/src/projects/query.ts").read_text("utf-8")
    assert options.count("@deprecated") == 2
    _link_dependencies(tmp_path / "sdk")
    _build(tmp_path, "query-consumer.ts")
    async with asyncio.timeout(30), serve(catalog) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "query.mjs", base.replace("ws://", "http://")
        )
    assert runtime.returncode == 0, runtime.stderr


def test_sdk_needs_no_query_library_by_default(tmp_path: Path) -> None:
    config = _query_project(
        tmp_path, options="", names='"http:status" = "query.status"'
    )
    generate(load_config(config))
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    package = json.loads((tmp_path / "sdk/package.json").read_bytes())
    assert "src/query/client.ts" in manifest["files"]
    assert "src/transport/query.ts" not in manifest["files"]
    assert "peerDependencies" not in package
    _build(tmp_path)


@pytest.mark.parametrize(
    ("names", "message"),
    [
        pytest.param(
            '"http:status" = "query.status"',
            "Namespace query collides",
            id="module",
        ),
        pytest.param(
            '"http:projects.get" = "projects.all"',
            "projects.all collides",
            id="namespace-key",
        ),
        pytest.param(
            '"http:projects.members.list_members" = "projects.all.members"',
            "projects.all collides",
            id="nested-namespace-key",
        ),
    ],
)
def test_query_options_reserve_their_module_and_namespace_keys(
    tmp_path: Path, names: str, message: str
) -> None:
    config = _query_project(tmp_path, names=names)
    with pytest.raises(ClientNameError, match=message):
        generate(load_config(config))


@pytest.mark.parametrize(
    ("options", "message"),
    [
        pytest.param(
            'tanstack-query = "react"', "must be a boolean", id="not-a-boolean"
        ),
        pytest.param(
            'tanstack-query = true\ntransports = ["sse"]',
            "needs the http transport",
            id="without-http",
        ),
        pytest.param(
            'tanstack-query = true\nlanguage = "python"',
            "does not accept .*tanstack-query",
            id="python",
        ),
    ],
)
def test_query_options_need_a_typescript_http_target(
    tmp_path: Path, options: str, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        generate(load_config(_query_project(tmp_path, options=options)))


def _query_project(
    root: Path, *, options: str = "tanstack-query = true", names: str = ""
) -> Path:
    config = _project(root, options)
    source = "tests.fixtures.projects.app:create_app"
    text = config.read_text("utf-8").replace(source, "tests.fixtures.app_sdk_query:app")
    config.write_text(text + names + "\n", encoding="utf-8")
    return config


@pytest.mark.asyncio
async def test_message_streams_and_dedicated_sockets_share_client_lifetime(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.socket_apps.generated_clients.automation:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path)
    async with asyncio.timeout(30), serve(automation) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "websockets.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


@pytest.mark.asyncio
async def test_dedicated_channels_run_on_session_connections(tmp_path: Path) -> None:
    config = _sessions_project(tmp_path)
    generate(load_config(config))
    _build(tmp_path, "sessions-consumer.ts")
    async with asyncio.timeout(30), serve(sessions) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "sessions.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "app", "streams"),
    [("app", sockets, "False"), ("mixed", mixed, "True")],
)
async def test_socket_only_sdk_opens_one_connection_per_call(
    tmp_path: Path, target: str, app: FastAPI, streams: str
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            f"tests.fixtures.app_sdk_sockets:{target}",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path, "socket-consumer.ts")
    async with asyncio.timeout(30), serve(app) as base:
        runtime = await asyncio.to_thread(
            _node,
            tmp_path,
            "socket-only.mjs",
            base.replace("ws://", "http://"),
            streams,
        )
        assert runtime.returncode == 0, runtime.stderr


@pytest.mark.asyncio
async def test_url_variables_are_typed_and_sent_like_http_parameters(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_variables:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path, "variables-consumer.ts")
    async with asyncio.timeout(30), serve(variables) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "variables.mjs", base.replace("ws://", "http://")
        )
        assert runtime.returncode == 0, runtime.stderr


@pytest.mark.asyncio
async def test_typed_binding_works_in_app_sdk_and_offline(tmp_path: Path) -> None:
    config = _project(tmp_path, 'bindings = ["room_binding:BINDING"]')
    (tmp_path / "room_binding.py").write_text(
        "from tests.fixtures.app_sdk_bindings import BINDING\n", encoding="utf-8"
    )
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_bindings:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    _build(tmp_path, "room-consumer.ts")
    async with asyncio.timeout(30), serve(rooms) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "rooms.mjs", base.replace("ws://", "http://")
        )
    assert runtime.returncode == 0, runtime.stderr


@pytest.mark.parametrize("bindings", ['"not-an-array"', '[""]', '["not-registered"]'])
def test_invalid_app_bindings_fail_before_writing(
    tmp_path: Path, bindings: str
) -> None:
    config = _project(tmp_path, f"bindings = {bindings}")
    with pytest.raises(ValueError, match="binding"):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


def test_session_operations_stay_in_their_namespace(tmp_path: Path) -> None:
    config = _sessions_project(tmp_path)
    with config.open("a", encoding="utf-8") as file:
        file.write('"websocket:terminal.write" = "jobs.write"\n')
    with pytest.raises(
        ClientNameError, match=r"must stay inside terminal.*jobs\.write"
    ):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize(
    ("transport", "app"),
    [
        ("websocket", "tests.fixtures.projects.app:create_app"),
        ("sse", "tests.fixtures.projects.app:create_app"),
    ],
)
def test_selected_transport_builds_without_unused_http_calls(
    tmp_path: Path, transport: str, app: str
) -> None:
    _build_selected_transport(tmp_path, transport, app)


def test_webrtc_only_client_preserves_signaling_scheme(tmp_path: Path) -> None:
    _build_selected_transport(tmp_path, "webrtc", "tests.fixtures.app_sdk_webrtc:app")
    result = _node(tmp_path, "viewer-base-url.mjs")
    assert result.returncode == 0, result.stderr


def _build_selected_transport(tmp_path: Path, transport: str, app: str) -> None:
    config = _project(tmp_path, f'transports = ["{transport}"]')
    config.write_text(
        config.read_text().replace("tests.fixtures.projects.app:create_app", app)
    )
    generate(load_config(config))
    runtime = tmp_path / "sdk/src/transport"
    assert not (runtime / "http.ts").exists()
    assert (runtime / "http-errors.ts").is_file() == (transport == "sse")
    uses_fetch = "globalThis.fetch" in (runtime / "auth.ts").read_text()
    assert uses_fetch == (transport == "sse")
    _build(tmp_path, "websocket-consumer.ts" if transport == "websocket" else None)


def test_discriminated_members_require_their_tag(tmp_path: Path) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app", "tests.fixtures.app_sdk:app"
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    websocket = json.loads((tmp_path / "contracts/openrpc.json").read_bytes())
    assert websocket["components"]["schemas"]["Opened"]["required"] == ["id"]
    _build(tmp_path, "events-consumer.ts")


def test_models_shared_by_http_and_websocket_may_differ_in_annotations(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    generate(load_config(config))
    openapi = tmp_path / "contracts/openapi.json"
    document = json.loads(openapi.read_bytes())
    websocket = json.loads((tmp_path / "contracts/openrpc.json").read_bytes())
    shared = websocket["components"]["schemas"]["ProjectsCancelParams"]
    project_id = {**shared["properties"]["project_id"], "default": None}
    document["components"]["schemas"]["ProjectsCancelParams"] = {
        **shared,
        "description": "Sent over HTTP too.",
        "properties": {"project_id": project_id},
    }
    openapi.write_text(json.dumps(document), encoding="utf-8")
    result = generate(load_config(config), offline=True)[1]
    assert result.changes == (str(tmp_path / "sdk/.canon-app-sdk.json"),)
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )

    project_id["type"] = "string"
    openapi.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(
        UnsupportedContractError, match="Incompatible OpenRPC definition"
    ):
        generate(load_config(config), offline=True)


def test_websocket_model_alias_cannot_overwrite_internal_envelope(
    tmp_path: Path,
) -> None:
    config = _project(
        tmp_path, 'model-names = { ProjectsCancelParams = "ProjectsCancelRequest" }'
    )
    with pytest.raises(
        ClientNameError,
        match=r"ProjectsCancelParams.*internal OpenRPC schema.*ProjectsCancelRequest",
    ):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("placeholder", "placeholders"),
        ("collision", "collision"),
        ("duplicate", r"wire.shared(?=.*GET /shared)(?=.*GET /other)"),
        ("class-name", "SDK package collision"),
        ("client-member", "Reserved client path.*close"),
        ("encoding", "custom encoding"),
        ("reference", "local OpenAPI"),
        ("reserved-model", "model-names"),
        ("deepObject", "serialization"),
        ("object-query", "Unsupported wire shape"),
        ("header-array", "Unsupported wire shape"),
        ("required-nullable", "Unsupported wire shape"),
        ("nullable-items", "Unsupported wire shape"),
        ("idempotent", "x-canon-idempotent must be a boolean"),
        ("shared-input", "names both a path parameter and a query parameter"),
        ("camel-intersection", r"alias-id.*alias_id"),
        ("nested-intersection", r"alias-id.*alias_id"),
        ("camel-model", r"screen-name.*screen_name"),
        ("camel-input", r"item_id.*itemId"),
        ("unicode-normalization", "field collision.*größe"),
        ("camel-body", r"body"),
        ("2XX", "Unsupported response status"),
        ("default", "Unsupported response status.*default"),
    ],
)
def test_invalid_http_contract_leaves_prior_output_intact(  # noqa: C901, PLR0912, PLR0915 -- one scenario with shared setup
    tmp_path: Path, change: str, message: str
) -> None:
    config = _project(tmp_path)
    path = tmp_path / "contracts/openapi.json"
    document = _http_contract()
    path.write_text(json.dumps(document), encoding="utf-8")
    generate(load_config(config), offline=True)
    before = {p: p.read_bytes() for p in (tmp_path / "sdk").rglob("*") if p.is_file()}
    paths = document["paths"]
    if change == "idempotent":
        paths["/shared"]["get"]["x-canon-idempotent"] = "false"
    elif change == "placeholder":
        paths["/unexpected/{extra}"] = paths.pop("/shared")
    elif change in {"collision", "duplicate"}:
        paths["/other"] = {
            "get": {
                **paths["/shared"]["get"],
                "operationId": "wire.Shared"
                if change == "collision"
                else "wire.shared",
            }
        }
    elif change == "class-name":
        for name in ("a.client.x", "aB.c.y"):
            paths["/" + name] = {
                "get": {**paths["/shared"]["get"], "operationId": "wire." + name}
            }
    elif change == "client-member":
        paths["/other"] = {"get": {**paths["/shared"]["get"], "operationId": "close"}}
    elif change == "encoding":
        paths["/body"]["post"]["requestBody"]["content"]["multipart/form-data"][
            "encoding"
        ] = {"file": {"contentType": "image/png"}}
    elif change == "deepObject":
        params = paths["/path/{item_id}"]["get"]["parameters"]
        next(p for p in params if p["in"] == "query")["style"] = change
    elif change in {"camel-intersection", "nested-intersection"}:
        parts = [
            {"type": "object", "properties": {name: _STRING}}
            for name in ("alias-id", "alias_id")
        ]
        if change == "nested-intersection":
            parts = [
                {"properties": {"members": {"type": "array", "items": part}}}
                for part in parts
            ]
        document["components"]["schemas"]["Echo"] = {"allOf": parts}
    elif change == "camel-model":
        document["components"]["schemas"]["Echo"]["properties"].update(
            {"screen-name": _STRING, "screen_name": _STRING}
        )
    elif change == "unicode-normalization":
        document["components"]["schemas"]["Echo"]["properties"].update(
            {"gro\u0308ße": _STRING, "größe": _STRING}
        )
    elif change == "camel-input":
        paths["/path/{item_id}"]["get"]["parameters"].append(
            {"name": "itemId", "in": "query", "schema": _STRING}
        )
    elif change == "camel-body":
        paths["/body"]["post"]["parameters"] = [
            {"name": "Body", "in": "query", "schema": _STRING}
        ]
    elif change == "shared-input":
        paths["/path/{item_id}"]["get"]["parameters"].append(
            {"name": "item_id", "in": "query", "schema": _STRING}
        )
    elif change in {"required-nullable", "nullable-items"}:
        param = next(
            p
            for p in paths["/path/{item_id}"]["get"]["parameters"]
            if p["name"] == "ids"
        )
        nullable = {"anyOf": [_STRING, {"type": "null"}]}
        param["required"] = change == "required-nullable"
        param["schema"] = (
            nullable if param["required"] else {"type": "array", "items": nullable}
        )
    elif change in {"object-query", "header-array"}:
        param = next(
            p
            for p in paths["/path/{item_id}"]["get"]["parameters"]
            if p["name"] == ("ids" if change == "object-query" else "X-ID")
        )
        param["schema"] = (
            {"type": "object"}
            if change == "object-query"
            else {"type": "array", "items": _STRING}
        )
    elif change == "default":
        paths["/shared"]["get"]["responses"] = {
            "default": paths["/shared"]["get"]["responses"]["200"]
        }
    elif change == "2XX":
        paths["/shared"]["get"]["responses"][change] = {"description": "unsupported"}
    elif change == "reserved-model":
        document["components"]["schemas"]["Client"] = {"type": "string"}
    else:
        document["components"]["schemas"]["Echo"] = {"$ref": "elsewhere.json#/Echo"}
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(GenerationError, match=message):
        generate(load_config(config), offline=True)
    assert {
        p: p.read_bytes() for p in (tmp_path / "sdk").rglob("*") if p.is_file()
    } == before


def _authenticated(app: ASGIApp) -> ASGIApp:
    async def serve_request(scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and not scope["path"].startswith("/start/")
            and Request(scope).headers.get("authorization") != "Bearer current"
        ):
            await Response(status_code=401)(scope, receive, send)
        elif (
            scope["type"] == "http"
            and scope["path"].endswith("/events")
            and Request(scope).headers.get("X-Stream-Tag") != "test"
        ):
            await Response(status_code=400)(scope, receive, send)
        elif scope["type"] == "websocket":
            socket = WebSocket(scope, receive, send)
            ticket = socket.query_params.get("ticket")
            if ticket == "expired":
                await socket.accept()
                await socket.receive()
                await socket.close(code=1008, reason="credentials_expired")
            elif ticket != "current":
                await socket.close(code=1008)
            else:
                await app(scope, receive, send)
        else:
            await app(scope, receive, send)

    return serve_request


def _project(root: Path, options: str = "") -> Path:
    (root / "contracts").mkdir()
    path = root / "fastapi-canon.toml"
    path.write_text(
        '[codegen]\nversion=2\napp="tests.fixtures.projects.app:create_app"\n'
        '[codegen.targets.sdk]\ngenerator="app-sdk"\noutput="sdk"\npackage-name="@example/api"\n'
        f"{options}\n[codegen.targets.sdk.operation-names]\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    ("language", "alias", "member"),
    [
        ("python", "sessions.chat_url", "sessions.chat_url"),
        ("typescript", "sessions.chatUrl", "sessions.chatUrl"),
        ("typescript", "sessions.chat_url", "sessions.chatUrl"),
    ],
)
def test_an_operation_cannot_replace_a_socket_url_method(
    tmp_path: Path, language: str, alias: str, member: str
) -> None:
    (tmp_path / "contracts").mkdir()
    config = tmp_path / "fastapi-canon.toml"
    config.write_text(
        '[codegen]\nversion=2\napp="tests.fixtures.app_sdk_sockets:mixed"\n'
        f'[codegen.targets.sdk]\ngenerator="app-sdk"\nlanguage="{language}"\n'
        'output="sdk"\n[codegen.targets.sdk.operation-names]\n'
        f'"websocket:screen.snapshots" = "{alias}"\n',
        encoding="utf-8",
    )
    with pytest.raises(ClientNameError, match=f"collision at {member}"):
        generate(load_config(config))


@pytest.mark.parametrize(
    ("alias", "export"),
    [
        ("create_client", "createClient"),
        ("problem_from", "problemFrom"),
        ("is_http_error", "isHttpError"),
    ],
)
def test_typescript_alias_cannot_shadow_a_package_export(
    tmp_path: Path, alias: str, export: str
) -> None:
    config = _project(tmp_path)
    with config.open("a", encoding="utf-8") as file:
        file.write(f'"http:projects.get" = "{alias}.by_id"\n')
    with pytest.raises(ClientNameError, match=export):
        generate(load_config(config))
    assert not (tmp_path / "sdk").exists()


def test_viewer_rejects_duplicate_typescript_parameters(tmp_path: Path) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_webrtc:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    path = tmp_path / "contracts/webrtc.json"
    contract = json.loads(path.read_bytes())
    viewer = next(s for s in contract["sessions"] if s["name"] == "cameras.watch")
    viewer["query"]["cameraId"] = viewer["query"]["quality"]
    path.write_text(json.dumps(contract))
    with pytest.raises(ClientNameError, match=r"camera_id.*cameraId"):
        generate(load_config(config), offline=True)


async def test_generated_viewer_paths_options_and_cancellation(tmp_path: Path) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_webrtc:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    assert (
        generate(load_config(config), offline=True, check=True)[1].status == "current"
    )
    _build(tmp_path, "viewer-consumer.ts")
    async with asyncio.timeout(30), serve(video_app) as base:
        runtime = await asyncio.to_thread(
            _node, tmp_path, "viewer.mjs", base.replace("ws://", "http://")
        )
    assert runtime.returncode == 0, runtime.stderr


def _sessions_project(root: Path) -> Path:
    config = _project(
        root,
        'model-names = { TerminalWriteParams = "TerminalInput", Chunk = "TerminalIOFrame" }',
    )
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_sessions:app",
        ),
        encoding="utf-8",
    )
    return config


def _build(root: Path, usage: str | None = None) -> None:
    node = shutil.which("node")
    tsc = _ROOT / "node_modules/typescript/bin/tsc"
    if not node or not tsc.is_file():
        pytest.skip("Install the pinned TypeScript dependencies to compile the SDK")
    subprocess.run([node, str(tsc), "-p", "sdk"], cwd=root, check=True, timeout=40)
    if usage is None:
        return
    project = root / "sdk"
    shutil.copyfile(_ROOT / "tests/typescript/app-sdk" / usage, project / "consumer.ts")
    subprocess.run(
        [
            node,
            str(tsc),
            "--module",
            "NodeNext",
            "--target",
            "ES2022",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--strict",
            "--noUncheckedIndexedAccess",
            "--exactOptionalPropertyTypes",
            "--noEmit",
            "--ignoreConfig",
            "consumer.ts",
        ],
        cwd=project,
        check=True,
        timeout=40,
    )


def _link_dependencies(project: Path) -> None:
    modules = _ROOT / "node_modules"
    if not (modules / "@tanstack/query-core").is_dir():
        pytest.skip("Install the pinned TypeScript dependencies to compile the SDK")
    link = project / "node_modules"
    if os.name != "nt":
        link.symlink_to(modules, target_is_directory=True)
        return
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(modules)],
        check=True,
        capture_output=True,
        timeout=20,
    )


def _node(root: Path, script: str, *args: str) -> subprocess.CompletedProcess[str]:
    shutil.copyfile(_ROOT / "tests/typescript/app-sdk" / script, root / "sdk" / script)
    return subprocess.run(
        ["node", script, *args],
        cwd=root / "sdk",
        capture_output=True,
        text=True,
        timeout=20,
    )


def _http_contract() -> dict[str, Any]:
    def response(media: str, schema: Any = None) -> dict[str, Any]:
        return {"description": "response", "content": {media: {"schema": schema or {}}}}

    def operation(name: str, responses: Any, **kwargs: Any) -> dict[str, Any]:
        return {"operationId": "wire." + name, "responses": responses, **kwargs}

    def param(name: str, location: str, schema: Any, **kwargs: Any) -> dict[str, Any]:
        return {"name": name, "in": location, "schema": schema, **kwargs}

    strings = {"type": "array", "items": _STRING}
    ok = {"200": response("application/json", {"$ref": "#/components/schemas/Echo"})}
    failures = {"4XX": {"description": "rejected"}, "5XX": {"description": "failure"}}
    paths = {
        "/shared": {"get": operation("shared", {**ok, **failures})},
        "/path/{item_id}": {
            "parameters": [
                param("item_id", "path", _STRING, required=True),
                param("x-id", "header", _STRING),
            ],
            "get": operation(
                "encode",
                ok,
                parameters=[
                    param("item_id", "path", _STRING, required=True),
                    param("ids", "query", strings),
                    param("page_size", "query", {"type": "integer"}),
                    param("empty", "query", _STRING),
                    param("body", "query", _STRING),
                    param("X-ID", "header", _STRING, required=True),
                ],
            ),
        },
        "/body": {
            "post": operation(
                "body",
                ok,
                requestBody={
                    "required": True,
                    "content": {
                        "application/vnd.test+json": {
                            "schema": {
                                "anyOf": [
                                    {"type": "null"},
                                    {"$ref": "#/components/schemas/Record"},
                                ]
                            }
                        },
                        "multipart/form-data": {
                            "schema": {"$ref": "#/components/schemas/Upload"}
                        },
                        "application/x-www-form-urlencoded": {
                            "schema": {"type": "object", "properties": {"ids": strings}}
                        },
                        "application/octet-stream": {},
                        "text/plain": {},
                    },
                },
            )
        },
        "/result/{mode}": {
            "get": operation(
                "result",
                {
                    "200": response("application/json", _STRING),
                    "201": response("image/*"),
                    "202": response("text/plain"),
                    "204": {"description": "empty"},
                    "304": {"description": "cached"},
                    "206": response("application/json", _STRING),
                },
                parameters=[param("mode", "path", _STRING, required=True)],
            )
        },
        "/head": {
            "head": operation("head", {"200": response("application/json", _STRING)})
        },
        "/redirect": {
            "get": operation("redirect", {"303": {"description": "location"}})
        },
        "/pending": {"get": operation("pending", ok)},
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Wire tests", "version": "1"},
        "paths": paths,
        "components": {
            "schemas": {
                "Node": {
                    "type": "object",
                    "additionalProperties": {"$ref": "#/components/schemas/Node"},
                },
                **{
                    name: {
                        "type": "object",
                        "properties": {
                            "type": {"const": "order"},
                            "code": {"const": code},
                        },
                    }
                    for name, code in (
                        ("EventOne", "order.created"),
                        ("EventTwo", "order_created"),
                    )
                },
                "Opaque": True,
                "OpaqueAlias": {"$ref": "#/components/schemas/Opaque"},
                "Echo": {
                    "type": "object",
                    "additionalProperties": True,
                    "properties": {
                        "metadata": {"$ref": "#/components/schemas/OpaqueAlias"},
                        "internal": {"$ref": "#/components/schemas/Forbidden"},
                    },
                },
                "Forbidden": False,
                "Record": {
                    "type": "object",
                    "required": ["id", "secret"],
                    "properties": {
                        "id": {"type": "integer", "readOnly": True},
                        "secret": {"type": "string", "writeOnly": True},
                    },
                },
                "Upload": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "tag": strings,
                    },
                },
            }
        },
    }


def test_recursive_union_work_and_forward_compatible_enums(tmp_path: Path) -> None:
    config = _project(tmp_path)
    document = _http_contract()
    schemas = document["components"]["schemas"]
    props: dict[str, Any] = {
        "author": {"anyOf": [{"type": "null"}, {"$ref": "#/components/schemas/Author"}]}
    }
    schemas["Author"] = {
        "type": "object",
        "properties": {"display_name": _STRING, "role": {"enum": ["admin", "member"]}},
        "required": ["display_name", "role"],
    }
    schemas["Card"] = {
        "type": "object",
        "properties": {
            "payment_kind": {"const": "card"},
            "currency": {"const": "EUR"},
            "country": {"const": "DE"},
            "card_id": _STRING,
        },
    }
    schemas["Bank"] = {
        "type": "object",
        "properties": {
            "payment_kind": {"const": "bank"},
            "currency": _STRING,
            "country": _STRING,
            "bank_id": _STRING,
        },
    }
    mapping = {"card": "#/components/schemas/Card", "bank": "#/components/schemas/Bank"}
    methods = [{"$ref": ref} for ref in mapping.values()]
    props["payment"] = {
        "oneOf": methods,
        "discriminator": {"propertyName": "payment_kind", "mapping": mapping},
    }
    props["receipt"] = {"anyOf": methods}
    for key in ("tagged", "untyped"):
        child: dict[str, Any] = {
            "type": "object",
            "properties": {
                "leaf_id": {"type": "integer"},
                "restart": {"$ref": f"#/components/schemas/{key}12"},
            },
        }
        for depth in range(13):
            variants = []
            for choice in ("left", "right"):
                fields = {"next_step": child}
                if key == "tagged":
                    fields["variant"] = {"const": choice}
                else:
                    fields[choice] = _STRING
                variants.append(
                    {"type": "object", "properties": fields, "required": ["next_step"]}
                )
            name = f"{key}{depth}"
            schemas[name] = {"anyOf": variants}
            child = {"$ref": f"#/components/schemas/{name}"}
        props[key] = child
    media = {"application/json": {"schema": {"type": "object", "properties": props}}}
    document["paths"]["/tree"] = {
        "post": {
            "operationId": "wire.tree",
            "requestBody": {"required": True, "content": media},
            "responses": {"200": {"description": "tree", "content": media}},
        }
    }
    (tmp_path / "contracts/openapi.json").write_text(json.dumps(document))
    generate(load_config(config), offline=True)
    _build(tmp_path)
    runtime = _node(tmp_path, "projection.mjs")
    assert runtime.returncode == 0, runtime.stdout + runtime.stderr


def test_untagged_unions_select_the_variant_that_fits(tmp_path: Path) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_unions:app",
        ),
        encoding="utf-8",
    )
    generate(load_config(config))
    _build(tmp_path)
    runtime = _node(tmp_path, "unions.mjs")
    assert runtime.returncode == 0, runtime.stdout + runtime.stderr


def test_websocket_namespaces_can_match_typescript_builtins_and_index(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text().replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_names:app",
        )
    )
    generate(load_config(config))
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    for name in ("index", "record", "promise"):
        assert manifest["operations"][f"websocket:{name}.read"] == {
            "client": f"{name}.read"
        }
    _build(tmp_path, "names-consumer.ts")


@pytest.mark.parametrize(
    "model",
    [
        "ViewerSession",
        "ViewerOptions",
        "ViewerVideoStats",
        "ViewerClose",
        "WebRtcSession",
        "MediaOptions",
    ],
)
def test_viewer_exports_cannot_shadow_models(tmp_path: Path, model: str) -> None:
    config = _project(tmp_path)
    config.write_text(
        config.read_text().replace(
            "tests.fixtures.projects.app:create_app",
            "tests.fixtures.app_sdk_webrtc:app",
        )
    )
    generate(load_config(config))
    path = tmp_path / "contracts/openapi.json"
    contract = json.loads(path.read_bytes())
    schemas = contract.setdefault("components", {}).setdefault("schemas", {})
    schemas[model] = {"type": "object", "properties": {"model_id": _STRING}}
    contract["paths"]["/viewer"] = {
        "get": {
            "operationId": "cameras.find",
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": f"#/components/schemas/{model}"}
                        }
                    },
                }
            },
        }
    }
    path.write_text(json.dumps(contract))
    with pytest.raises(ClientNameError, match=rf"{model}.*model-names"):
        generate(load_config(config), offline=True)
    config.write_text(
        config.read_text().replace(
            "[codegen.targets.sdk.operation-names]",
            f'model-names = {{ {model} = "ViewerRecord" }}',
        )
    )
    generate(load_config(config), offline=True)
    if model == "ViewerSession":
        _build(tmp_path)


def test_typescript_keeps_unicode_operation_and_parameter_names(
    tmp_path: Path,
) -> None:
    config = _project(tmp_path)
    document = _http_contract()
    operation = document["paths"]["/shared"]["get"]
    operation["operationId"] = "maße.höhe_ändern"
    operation["parameters"] = [
        {"in": "query", "name": "höhe_in_cm", "required": True, "schema": _STRING}
    ]
    contract = tmp_path / "contracts/openapi.json"
    contract.write_text(json.dumps(document))
    generate(load_config(config), offline=True)
    manifest = json.loads((tmp_path / "sdk/.canon-app-sdk.json").read_bytes())
    assert (
        manifest["operations"]["http:maße.höhe_ändern"]["client"] == "maße.höheÄndern"
    )
    _build(tmp_path, "unicode-consumer.ts")
