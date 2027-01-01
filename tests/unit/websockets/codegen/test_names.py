import json
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from fastapi_canon.codegen import pascal_case, snake_case, typescript_identifier
from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    TypeScriptClientOptions,
    UnsupportedSchemaError,
)
from tests.fixtures.websocket_runtime import (
    render_python_runtime,
    render_typescript_runtime,
    write_python_runtime,
    write_typescript_runtime,
)
from tests.unit.websockets.codegen.helpers import imported_package


def test_identifier_styles_handle_acronyms_stably() -> None:
    assert snake_case("parseURL") == "parse_url"
    assert snake_case("HTTPStatus") == "http_status"
    assert typescript_identifier("parseURL") == "parseUrl"
    assert pascal_case("browser-nav") == "BrowserNav"


@pytest.mark.parametrize(
    ("wire", "member"),
    [
        ("größe", "größe"),
        ("größen_maße", "größenMaße"),
        ("GRÖSSEInCM", "grösseInCm"),
        ("mu\u0308nzen_zählen", "münzenZählen"),
        ("東京_住所", "東京住所"),
        ("élément_δ", "élémentΔ"),
        ("12_élèves", "_12Élèves"),
    ],
)
def test_non_ascii_names_preserve_letters(wire: str, member: str) -> None:
    assert typescript_identifier(wire) == member


@pytest.mark.parametrize(
    ("language", "variable"),
    [
        ("typescript", "signal"),
        ("typescript", "lazy"),
        ("typescript", "reconnect"),
        ("typescript", "onCredentialsExpired"),
        ("typescript", "reconnectInitialDelayMs"),
        ("typescript", "reconnect_max_delay_ms"),
        ("typescript", "requestTimeoutMs"),
        ("typescript", "url"),
        ("python", "url"),
        ("python", "lazy"),
        ("python", "reconnect"),
        ("python", "reconnect_initial_delay_seconds"),
        ("python", "reconnect_max_delay_seconds"),
        ("python", "headers"),
        ("python", "cls"),
    ],
)
def test_connection_options_cannot_collide_with_url_variables(
    document: dict[str, Any], language: str, variable: str
) -> None:
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": "primary",
            "url": f"wss://example.test/{{{variable}}}",
            "variables": {variable: {"default": "project"}},
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
    ]
    with pytest.raises(UnsupportedSchemaError, match="connect options"):
        if language == "python":
            render_python_runtime(deployed, PythonClientOptions(package="client"))
        else:
            render_typescript_runtime(deployed, TypeScriptClientOptions())


def test_typescript_resolves_wire_connection_names_and_preserves_public_helpers(
    document: dict[str, Any],
    tmp_path: Path,
) -> None:
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": name,
            "url": f"wss://example.test/{{eager}}/{{project_id}}/{name}",
            "variables": {
                "project_id": {"default": "42"},
                "eager": {"default": "ws"},
            },
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
        for name in (
            "primary",
            "project_session",
            "task-session",
            "delete",
            "websocket_projects_project_id_session",
        )
    ]
    for route in (*deployed["methods"], *deployed["x-canon-streams"]):
        route["servers"] = [{"name": "primary"}]
    primary: dict[str, Any] = deployed["servers"][0]
    primary["url"] += "/{constructor}/{__proto__}"
    primary["variables"]["constructor"] = {"default": "first"}
    primary["variables"]["__proto__"] = {"default": "second"}
    write_typescript_runtime(deployed, tmp_path / "sdk", TypeScriptClientOptions())
    render_python_runtime(deployed, PythonClientOptions(package="client"))
    (tmp_path / "package.json").write_text('{"type":"commonjs"}', encoding="utf-8")
    node = shutil.which("node")
    compiler = Path(__file__).resolve().parents[4] / "node_modules/typescript/bin/tsc"
    if node is None or not compiler.is_file():
        pytest.skip("Node.js and the installed TypeScript compiler are required")
    compiled = subprocess.run(
        [
            node,
            str(compiler),
            "--strict",
            "--target",
            "ES2022",
            "--rewriteRelativeImportExtensions",
            "--module",
            "commonjs",
            "--lib",
            "ES2022,DOM,ESNext.Disposable",
            "--outDir",
            str(tmp_path / "js"),
            str(tmp_path / "sdk/endpoints.ts"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    runner = tmp_path / "check.cjs"
    runner.write_text(
        "const {resolveEndpoints, connections, endpoints} = "
        'require("./js/sdk/endpoints.js");\n'
        "console.log(JSON.stringify({\n"
        "  resolved: Object.fromEntries(\n"
        '    resolveEndpoints({project_id: "42"}).map(e => [e.connection, e.url])),\n'
        '  keyword: endpoints.delete({projectId: "7"}).url,\n'
        '  reserved: endpoints.primary({_constructor: "a", proto: "b"}).url,\n'
        "  publicName: connections.projectSession.name,\n"
        '  helperName: endpoints.projectSession({projectId: "42"}).connection,\n'
        "}));\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [node, str(runner)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "resolved": {
            "primary": "wss://example.test/ws/42/primary/first/second",
            "project_session": "wss://example.test/ws/42/project_session",
            "task-session": "wss://example.test/ws/42/task-session",
            "delete": "wss://example.test/ws/42/delete",
            "websocket_projects_project_id_session": "wss://example.test/ws/42/websocket_projects_project_id_session",
        },
        "keyword": "wss://example.test/ws/7/delete",
        "reserved": "wss://example.test/ws/42/primary/a/b",
        "publicName": "project_session",
        "helperName": "project_session",
    }


@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize(
    "name",
    ["close", "closed", "state", "states", "droppedStreamMessages", "withTransports"],
)
def test_root_operations_cannot_shadow_client_lifecycle(
    document: dict[str, Any],
    language,
    name,
) -> None:
    collision = deepcopy(document)
    python_names = {
        "close": "aclose",
        "droppedStreamMessages": "dropped_stream_messages",
        "withTransports": "with_transports",
    }
    collision["methods"][0]["name"] = (
        python_names.get(name, name) if language == "python" else name
    )
    collision["methods"] = [collision["methods"][0]]

    with pytest.raises(UnsupportedSchemaError, match="root client"):
        if language == "python":
            render_python_runtime(collision, PythonClientOptions(package="client"))
        else:
            render_typescript_runtime(collision, TypeScriptClientOptions())


@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize(
    "name",
    [
        "WebSocketConnectError",
        "WebSocketConnectionLostError",
        "WebSocketRequestTimeoutError",
        "WebSocketConnectionState",
        "WebSocketStreamInfo",
        "WebSocketStreamOverflowHandler",
    ],
)
def test_sdk_error_names_cannot_be_shadowed_by_models(document, language, name):
    contract = json.loads(json.dumps(document).replace("GreetedResult", name))
    with pytest.raises(UnsupportedSchemaError, match=name):
        if language == "python":
            render_python_runtime(
                contract, PythonClientOptions(package="collision_client")
            )
        else:
            render_typescript_runtime(contract, TypeScriptClientOptions())


@pytest.mark.parametrize(
    "name", ["WebSocketOptions", "WebSocketTransport", "TasksClient", "ConnectionName"]
)
def test_typescript_model_cannot_shadow_package_export(document, name):
    contract = json.loads(json.dumps(document).replace("GreetedResult", name))
    with pytest.raises(UnsupportedSchemaError, match=name):
        render_typescript_runtime(
            contract, TypeScriptClientOptions(client_name="TasksClient")
        )


def test_python_wire_model_does_not_change_other_payloads(document, tmp_path):
    contract = json.loads(
        json.dumps(document)
        .replace("GreetedResult", "WireModel")
        .replace("GreetingSaid", "Zulu")
    )
    options = PythonClientOptions(package="wire_client")
    write_python_runtime(contract, tmp_path / options.package, options)
    with imported_package(tmp_path, options.package) as client:
        assert client.WireModel(names=["Ada"]).names == ["Ada"]
        assert client.Zulu(text="hi").text == "hi"


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_distinct_stream_paths_cannot_share_a_flat_route_key(document, language):
    contract = deepcopy(document)
    stream = contract["x-canon-streams"][0]
    contract["x-canon-streams"] = [
        dict(stream, name=name) for name in ("task.list_items", "task_list.items")
    ]
    with pytest.raises(
        UnsupportedSchemaError, match=r"task.list_items.*task_list.items"
    ):
        if language == "python":
            render_python_runtime(contract, PythonClientOptions(package="client"))
        else:
            render_typescript_runtime(contract, TypeScriptClientOptions())


def test_python_stream_cannot_overwrite_a_method_constant(document, options):
    contract = deepcopy(document)
    contract["methods"][0]["name"] = "task.list_items"
    contract["x-canon-streams"][0]["name"] = "task_list.items"
    with pytest.raises(UnsupportedSchemaError, match="TASK_LIST_ITEMS"):
        render_python_runtime(contract, options)
