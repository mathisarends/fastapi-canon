import importlib
import shutil
import subprocess
import sys
from collections.abc import Iterator
from copy import deepcopy
from textwrap import dedent
from types import ModuleType
from typing import Any

import pytest

from fastapi_canon.websockets.codegen import (
    PythonClientOptions,
    TypeScriptClientOptions,
)
from fastapi_canon.websockets.openrpc import render_openrpc
from tests.fixtures.contracts import WEBSOCKET_SERVER
from tests.fixtures.websocket_runtime import (
    write_python_runtime,
    write_typescript_runtime,
)
from tests.unit.websockets.codegen.helpers import imported_package
from tests.unit.websockets.conftest import greeting_protocol

PACKAGE = "greeting_client"


@pytest.fixture(scope="session")
def document() -> dict[str, Any]:
    return render_openrpc(
        greeting_protocol, title="Greeting", connections=(WEBSOCKET_SERVER,)
    )


@pytest.fixture(scope="session")
def options() -> PythonClientOptions:
    return PythonClientOptions(
        package=PACKAGE,
        client_name="GreetingClient",
        source="greeting.openrpc.json",
    )


@pytest.fixture(scope="session")
def generated_client(
    document: dict[str, Any],
    options: PythonClientOptions,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[ModuleType]:
    root = tmp_path_factory.mktemp("generated")
    write_python_runtime(document, root / PACKAGE, options)
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    try:
        yield importlib.import_module(f"{PACKAGE}.websocket")
    finally:
        sys.path.remove(str(root))
        for name in [
            name
            for name in sys.modules
            if name == PACKAGE or name.startswith(f"{PACKAGE}.")
        ]:
            del sys.modules[name]


@pytest.fixture(scope="session")
def compiled_typescript_sdk(document, tmp_path_factory):
    pnpm = shutil.which("pnpm.cmd") or shutil.which("pnpm")
    node = shutil.which("node.exe") or shutil.which("node")
    if pnpm is None or node is None:
        pytest.skip("Node.js and pnpm are required")
    root = tmp_path_factory.mktemp("typescript_cancellation")
    deployed = deepcopy(document)
    deployed["servers"] = [
        {
            "name": "websocket",
            "url": "ws://test",
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        }
    ]
    write_typescript_runtime(
        deployed,
        root / "generated",
        TypeScriptClientOptions(client_name="GreetingClient"),
    )
    (root / "types.ts").write_text(
        dedent("""
        import { GreetingClient, type WebSocketRequestOptions } from "./generated";
        import { WebSocketClientCore, defineRoute } from "./generated/core";
        const oldTransport = {
          async request(_method: string, _params?: object): Promise<unknown> {
            return {};
          },
          async *streamMessages() {},
          async close() {},
        };
        const client = new GreetingClient(oldTransport);
        const options: WebSocketRequestOptions = {
          signal: new AbortController().signal,
        };
        void client.greeting.say({ name: "Ada" }, options);
        void client.greeting.greeted(options);
        void client.greeting.say({ name: "Ada" });
        void client.greeting.greeted();
        const core = new WebSocketClientCore(oldTransport);
        void core.request(
          defineRoute<undefined, string>({ method: "ping" }),
          undefined,
          options,
        );
        // @ts-expect-error signals are AbortSignal instances
        void client.greeting.greeted({ signal: "invalid" });
        // @ts-expect-error required method params are still required
        void client.greeting.say(options);
    """),
        encoding="utf-8",
    )
    checked = subprocess.run(
        [
            pnpm,
            "exec",
            "tsc",
            "--strict",
            "--target",
            "ES2021",
            "--rewriteRelativeImportExtensions",
            "--module",
            "Node16",
            "--moduleResolution",
            "Node16",
            "--lib",
            "ES2021,DOM,ESNext.Disposable",
            "--skipLibCheck",
            "--outDir",
            str(root / "compiled"),
            str(root / "types.ts"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    return root, node


@pytest.fixture(scope="module")
def client_module(
    document: dict[str, Any],
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[ModuleType]:
    deployed = deepcopy(document)
    deployed["methods"] = [deployed["methods"][0]]
    deployed["methods"][0]["servers"] = [{"name": "primary"}]
    deployed["x-canon-streams"] = []
    deployed["servers"] = [
        {
            "name": "primary",
            "url": "wss://{host}/ws",
            "variables": {"host": {"default": "api.example.com"}},
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        },
        {
            "name": "secondary",
            "url": "wss://{host}/second",
            "variables": {"host": {"default": "api.example.com"}},
            "x-canon-transport": {"type": "websocket", "messageEncoding": "json"},
        },
    ]
    deployed["x-canon-binary-streams"] = [
        {
            "name": "greeting.frames",
            "url": "wss://{host}/frames",
            "direction": "server-to-client",
            "mediaType": "image/jpeg",
            "frameType": "binary",
            "variables": {"host": {"default": "api.example.com"}},
        }
    ]
    package = "connect_client"
    root = tmp_path_factory.mktemp("connect")
    write_python_runtime(
        deployed,
        root / package,
        PythonClientOptions(
            package=package,
            client_name="GreetingClient",
        ),
    )
    with imported_package(root, package) as module:
        yield module


@pytest.fixture
def pool_runtime(client_module):
    return importlib.import_module(f"{client_module.__name__}.internal")
