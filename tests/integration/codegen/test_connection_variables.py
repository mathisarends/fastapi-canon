import asyncio
import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from starlette.types import ASGIApp, Receive, Scope, Send

from fastapi_canon import export_contracts
from fastapi_canon.codegen import ClientNameError
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.websockets.codegen import UnsupportedSchemaError
from tests.fixtures.connection_variables import app
from tests.fixtures.server import serve

_ROOT = Path(__file__).parents[3]
_CLIENTS = _ROOT / "tests/typescript/app-sdk"


@pytest.fixture(scope="module")
def sdk(tmp_path_factory: pytest.TempPathFactory) -> ModuleType:
    root = tmp_path_factory.mktemp("python")
    _generate(root, 'language = "python"\npackage = "connection_variables_client"')
    sys.path.insert(0, str(root / "sdk"))
    try:
        return importlib.import_module("connection_variables_client")
    finally:
        sys.path.pop(0)


async def test_python_client_opens_one_connection_per_project(sdk: ModuleType) -> None:
    opened: list[str] = []
    async with (
        asyncio.timeout(20),
        serve(_recording(opened)) as base,
        sdk.ApiClient(base.replace("ws://", "http://")) as api,
    ):
        assert await api.projects.ping() == "pong"
        assert not hasattr(api.projects, "rename")
        with pytest.raises(TypeError, match="project_id"):
            api.projects.connect()
        assert opened == []
        async with (
            api.projects.connect(project_id="42") as first,
            api.projects.connect(project_id="a?x=1#ü %") as second,
            api.tasks.connect(project_id="7") as tasks,
        ):
            assert await first.rename(title="t") == "42: t"
            assert await second.rename(title="t") == "a?x=1#ü %: t"
            assert await second.members.count() == "a?x=1#ü %: 3"
            assert await tasks.create() == "7: created"
            async with first.titles() as titles:
                assert await anext(titles) == "42: first"
        assert opened == [
            "/projects/42/session",
            "/projects/a%3Fx%3D1%23%C3%BC%20%25/session",
            "/projects/7/session",
        ]
        opened.clear()
        with pytest.raises(sdk.WebSocketConnectError):
            async with api.projects.connect(project_id="a/b"):
                pass
        assert opened == ["/projects/a%2Fb/session"]


async def test_python_sockets_and_streams_keep_their_own_arguments(
    sdk: ModuleType,
) -> None:
    async with (
        asyncio.timeout(20),
        serve(app) as base,
        sdk.ApiClient(base.replace("ws://", "http://")) as api,
    ):
        async with api.projects.preview(project_id="2") as frames:
            assert await anext(frames) == b"2"
        async with api.projects.chat(project_id="3") as socket:
            assert await socket.receive() == "3"
        assert api.projects.chat_url(project_id="4") == f"{base}/projects/4/chat"


async def test_python_client_needs_a_host_variable_only_for_its_connection(
    sdk: ModuleType,
) -> None:
    opened: list[str] = []
    async with asyncio.timeout(20), serve(_recording(opened)) as base:
        url = base.replace("ws://", "http://")
        async with sdk.ApiClient(url) as api:
            for _ in range(2):
                with pytest.raises(ValueError, match="'host'"):
                    await api.status.ready()
            assert await api.projects.ping() == "pong"
            assert opened == []
        options = sdk.WebSocketOptions(host=base.removeprefix("ws://"))
        async with sdk.ApiClient(url, websocket=options) as api:
            assert await api.status.ready() == "ready"


async def test_python_client_fills_an_overridden_connection_url(
    sdk: ModuleType,
) -> None:
    async with asyncio.timeout(20), serve(app) as base:
        name = sdk.ConnectionName.WEBSOCKET_PROJECTS_PROJECT_ID_SESSION
        options = sdk.WebSocketOptions(
            connections={name: f"{base}/projects/{{project_id}}/session"}
        )
        async with (
            sdk.ApiClient("http://unused.test", websocket=options) as api,
            api.projects.connect(project_id="42") as project,
        ):
            assert await project.rename(title="t") == "42: t"


def test_python_client_types_the_connection_variables(tmp_path: Path) -> None:
    _generate(tmp_path, 'language = "python"\npackage = "connection_variables_client"')
    root = tmp_path / "sdk"
    (root / "consumer.py").write_text(
        """from typing import assert_type
from connection_variables_client import ApiClient, WebSocketOptions

async def use(api: ApiClient) -> None:
    async with api.projects.connect(project_id="42", reconnect=True) as project:
        assert_type(await project.rename(title="t"), str)
    api.projects.connect()
    WebSocketOptions(project_id="42")
""",
        encoding="utf-8",
    )
    (root / "ty.toml").write_text(
        '[environment]\npython-version = "3.12"\n', encoding="utf-8"
    )
    checked = subprocess.run(
        [sys.executable, "-m", "ty", "check", "--python", sys.executable],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "Found 2 diagnostics" in checked.stdout, checked.stdout + checked.stderr


async def test_typescript_client_opens_one_connection_per_project(
    tmp_path: Path,
) -> None:
    node = shutil.which("node")
    compiler = _ROOT / "node_modules/typescript/bin/tsc"
    if node is None or not compiler.is_file():
        pytest.skip("Install the pinned TypeScript dependencies to compile the SDK")
    _generate(tmp_path, 'package-name = "@example/api"')
    project = tmp_path / "sdk"
    for name in ("connection-variables.mjs", "connection-variables-consumer.ts"):
        shutil.copyfile(_CLIENTS / name, project / name)
    options = "--module NodeNext --target ES2022 --lib ES2022,DOM,ESNext.Disposable"
    for arguments in (
        ("-p", ".", "--noUncheckedIndexedAccess"),
        (
            *options.split(),
            *("--strict", "--exactOptionalPropertyTypes", "--noEmit"),
            *("--ignoreConfig", "connection-variables-consumer.ts"),
        ),
    ):
        compiled = await asyncio.to_thread(
            subprocess.run,
            [node, str(compiler), *arguments],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert compiled.returncode == 0, compiled.stdout
    opened: list[str] = []
    async with asyncio.timeout(30), serve(_recording(opened)) as base:
        ran = await asyncio.to_thread(
            subprocess.run,
            [node, "connection-variables.mjs", base.replace("ws://", "http://")],
            cwd=project,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
    assert ran.returncode == 0, ran.stderr
    assert opened == [
        "/projects/42/session",
        "/projects/a%3Fx%3D1%23%C3%BC%20%25/session",
        "/projects/7/session",
        "/projects/a%2Fb/session",
        "/projects/2/preview",
        "/projects/3/chat",
        "/ws",
    ]


@pytest.mark.parametrize("language", ["python", "typescript"])
def test_connection_variables_need_a_namespace(tmp_path: Path, language: str) -> None:
    contracts = export_contracts(app).documents
    contracts["openrpc"]["methods"][0]["name"] = "rename"
    with pytest.raises(UnsupportedSchemaError, match=r"'rename'.*project_id"):
        _generate(tmp_path, f'language = "{language}"', contracts)


def test_connection_variables_cannot_replace_connect_options(tmp_path: Path) -> None:
    contracts = export_contracts(app).documents
    contracts["openrpc"]["servers"][0].update(
        url="{baseUrl}/{reconnect}/session",
        variables={
            name: {"default": f"{{{name}}}"} for name in ("baseUrl", "reconnect")
        },
    )
    with pytest.raises(ClientNameError, match=r"projects\.connect.*reconnect"):
        _generate(tmp_path, 'language = "python"', contracts)


def _recording(opened: list[str]) -> ASGIApp:
    async def recorded(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            opened.append(scope["raw_path"].decode())
        await app(scope, receive, send)

    return recorded


def _generate(
    root: Path, settings: str, contracts: dict[str, dict] | None = None
) -> None:
    contracts = contracts or export_contracts(app).documents
    connections = {item["name"]: item for item in contracts["openrpc"]["servers"]}
    connections["websocket_ws"].update(
        url="ws://{host}/ws", variables={"host": {"default": "{host}"}}
    )
    (root / "contracts").mkdir()
    for name, document in contracts.items():
        (root / f"contracts/{name}.json").write_text(json.dumps(document), "utf-8")
    config = root / "fastapi-canon.toml"
    config.write_text(
        '[codegen]\nversion = 2\n[codegen.targets.sdk]\ngenerator = "app-sdk"\n'
        f'output = "sdk"\n{settings}\n',
        encoding="utf-8",
    )
    generate(load_config(config), offline=True)
