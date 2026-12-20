from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from dishka import Provider, Scope, provide
from fastapi import APIRouter, FastAPI
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.testclient import TestClient

from fastapi_canon import APIRouter as CanonRouter
from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    export_contracts,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.sse.canon import CanonStreamRouter
from fastapi_canon.websockets import (
    ProtocolDefinitionError,
    Socket,
    WebSocket,
    WebSocketChannel,
)
from fastapi_canon.websockets.adapters.fastapi import CanonWebSocketRouter
from tests.fixtures.websockets import socket_of


def test_export_resolves_generated_params_names_across_mounted_namespaces() -> None:
    tasks = WebSocketChannel(namespace="tasks")

    @tasks.stream()
    async def watch(limit: int) -> AsyncIterator[int]:
        yield limit

    dotted = WebSocketChannel(namespace="draft.team")
    dotted.include_channel(tasks)

    @dotted.method("tasks.rename")
    async def rename_title(title: str) -> str:
        return title

    underscored = WebSocketChannel(namespace="draft_team")
    underscored.include_channel(tasks)

    @underscored.method("tasks.rename")
    async def rename_number(number: int) -> int:
        return number

    published = WebSocket("/published", default_namespace="published")

    @published.method()
    async def archive(force: bool) -> bool:
        return force

    def export(first: WebSocketChannel, second: WebSocketChannel) -> dict[str, Any]:
        router = CanonRouter()
        router.include_websocket(WebSocket("/first", channels=[first]))
        router.include_websocket(WebSocket("/second", channels=[second]))
        router.include_websocket(published)
        app = FastAPI()
        app.include_router(router)
        document = export_contracts(app).openrpc
        assert document is not None
        return document

    document = export(dotted, underscored)
    reordered = export(underscored, dotted)

    methods = {method["name"]: method for method in document["methods"]}
    assert set(methods) == {
        "draft.team.tasks.rename",
        "draft_team.tasks.rename",
        "published.archive",
    }
    schemas = document["components"]["schemas"]
    assert schemas == reordered["components"]["schemas"]
    for name, field, field_type in (
        ("draft.team.tasks.rename", "title", "string"),
        ("draft_team.tasks.rename", "number", "integer"),
    ):
        method = methods[name]
        params = method["x-rpc-params-schema"]
        schema = schemas[params["$ref"].rsplit("/", 1)[1]]
        request = schemas[method["x-rpc-request-schema"]["$ref"].rsplit("/", 1)[1]]
        assert schema["required"] == [field]
        assert schema["properties"][field]["type"] == field_type
        assert request["properties"]["method"]["const"] == name
        assert request["properties"]["params"] == params
    assert methods["published.archive"]["x-rpc-params-schema"] == {
        "$ref": "#/components/schemas/PublishedArchiveParams"
    }
    streams = document["x-rpc-streams"]
    assert {stream["name"] for stream in streams} == {
        "draft.team.tasks.watch",
        "draft_team.tasks.watch",
    }
    stream_refs = {stream["params"]["$ref"] for stream in streams}
    assert len(stream_refs) == 2
    assert all(
        schemas[ref.rsplit("/", 1)[1]]["properties"]["limit"]["type"] == "integer"
        for ref in stream_refs
    )


def test_export_matches_registered_http_sse_and_rpc_paths() -> None:
    channel = WebSocketChannel(namespace="control")

    @channel.method()
    async def ping() -> str:
        return "pong"

    @channel.stream(content_type="image/jpeg")
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    rpc = CanonWebSocketRouter()
    rpc.socket("/control", channels=[channel], name="control")
    rpc.stream("/frames", frames)

    http = CanonStreamRouter()

    @http.get("/status", operation_id="tunnel.status")
    async def status() -> str:
        return "ok"

    @http.stream("/events", operation_id="tunnel.events")
    async def events() -> AsyncIterator[str]:
        yield "ready"

    parent = APIRouter(prefix="/projects/{projectId}/sessions/{sessionId}")
    parent.include_router(rpc)
    parent.include_router(http)
    app = FastAPI(title="Browser tunnel")
    app.include_router(parent, prefix="/api/v1")
    prefix = "/api/v1/projects/{projectId}/sessions/{sessionId}"

    contracts = export_contracts(app, base_url="https://api.example.test")

    assert contracts.openapi is not None
    assert (
        contracts.openapi["paths"][prefix + "/status"]["get"]["operationId"]
        == "tunnel.status"
    )
    assert (
        "text/event-stream"
        in contracts.openapi["paths"][prefix + "/events"]["get"]["responses"]["200"][
            "content"
        ]
    )
    assert contracts.openrpc is not None
    server = contracts.openrpc["servers"][0]
    assert server["url"] == "wss://api.example.test" + prefix + "/control"
    assert set(server["variables"]) == {"projectId", "sessionId"}
    assert contracts.openrpc["methods"][0]["servers"] == [server]
    assert (
        contracts.openrpc["x-rpckit-binary-streams"][0]["url"]
        == "wss://api.example.test" + prefix + "/frames"
    )
    with (
        TestClient(app) as client,
        client.websocket_connect("/api/v1/projects/p/sessions/s/control") as socket,
    ):
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "control.ping"})
        assert socket.receive_json() == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": "pong",
        }


def test_export_omits_unmounted_endpoints_and_keeps_service_contract_independent() -> (
    None
):
    public = WebSocketChannel(namespace="public")
    private = WebSocketChannel(namespace="private")

    @public.method()
    async def ping() -> str:
        return "pong"

    @private.method()
    async def secret() -> str:
        return "private"

    service = CanonWebSocketRouter()
    selected = service.socket("/rpc", channels=[public], name="public")
    service.socket("/private", channels=[private], name="private")
    routes = CanonWebSocketRouter()
    routes.mount(selected)
    app = FastAPI()
    app.include_router(routes, prefix="/api")

    document = export_contracts(app, kinds=["openrpc"]).openrpc

    assert document is not None
    assert [method["name"] for method in document["methods"]] == ["public.ping"]
    assert document["servers"][0]["url"] == "{baseUrl}/api/rpc"
    standalone = service.contract(
        title="Service", base_url="ws://localhost"
    ).to_openrpc()
    assert {method["name"] for method in standalone["methods"]} == {
        "public.ping",
        "private.secret",
    }


def test_export_reads_custom_handlers_and_mounted_subapplications() -> None:
    channel = WebSocketChannel(namespace="custom")

    @channel.method()
    async def ping() -> None:
        return None

    async def handler(websocket: FastAPIWebSocket) -> None:
        await websocket.accept()
        await websocket.close()

    routes = CanonWebSocketRouter()
    routes.socket("/rpc", channels=[channel], name="custom", serve=handler)
    child = FastAPI()
    child.include_router(routes, prefix="/v1")
    app = FastAPI()
    app.mount("/backend", child)

    document = export_contracts(app, kinds=["openrpc"]).openrpc

    assert document is not None
    assert document["servers"][0]["url"] == "{baseUrl}/backend/v1/rpc"


def test_export_disambiguates_default_rpc_names_using_mount_prefixes() -> None:
    app = FastAPI()

    for namespace, explicit_name in (
        ("tasks", None),
        ("users", None),
        ("health", "probe"),
    ):
        channel = WebSocket("/ws", default_namespace=namespace, name=explicit_name)

        @channel.method()
        async def ping() -> str:
            return "pong"

        router = CanonRouter()
        router.include_websocket(channel)
        app.include_router(router, prefix=f"/{namespace}")

    document = export_contracts(app, kinds=["openrpc"]).openrpc
    assert document is not None
    assert {
        method["name"]: (method["servers"][0]["name"], method["servers"][0]["url"])
        for method in document["methods"]
    } == {
        "tasks.ping": ("rpc_tasks_ws", "{baseUrl}/tasks/ws"),
        "users.ping": ("rpc_users_ws", "{baseUrl}/users/ws"),
        "health.ping": ("probe", "{baseUrl}/health/ws"),
    }


def test_export_rejects_ambiguous_multiple_mounts_with_both_paths() -> None:
    channel = WebSocketChannel(namespace="jobs")

    @channel.method()
    async def ping() -> None:
        return None

    router = CanonWebSocketRouter("/rpc", channels=[channel])
    app = FastAPI()
    app.include_router(router, prefix="/v1")
    app.include_router(router, prefix="/v2")

    with pytest.raises(ProtocolDefinitionError, match="'/v1/rpc' and '/v2/rpc'"):
        export_contracts(app, kinds=["openrpc"])


def test_export_never_enters_lifespan_and_absent_transports_are_none() -> None:
    class RuntimeProvider(Provider):
        @provide(scope=Scope.APP)
        def secret(self) -> str:
            raise AssertionError("Export must not resolve provider functions")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        raise AssertionError("Runtime must not start during contract export")
        yield

    app = Composition(
        features=[Feature(name="runtime", providers=[RuntimeProvider])]
    ).build(FastAPI(lifespan=lifespan))
    contracts = export_contracts(app)

    assert set(contracts.documents) == {"openapi"}
    assert contracts.openrpc is None
    assert app.openapi()["openapi"] == "3.1.0"


@pytest.mark.parametrize("select_feature", [False, True], ids=["full", "feature"])
def test_export_preserves_raw_sockets_and_composed_error_catalog(
    select_feature: bool,
) -> None:
    class Missing(Exception):
        pass

    missing = Error(error=Missing, status=404, code="missing", title="Missing")
    channel = WebSocketChannel(namespace="browser")

    @channel.method(raises=[missing])
    async def open() -> None:
        raise Missing()

    @socket_of(channel)
    async def frames(socket: Inject[Socket]) -> None:
        await socket.close()

    routes = CanonWebSocketRouter()
    routes.socket("/control", channels=[channel], name="control")
    routes.socket("/frames", frames)
    feature = Feature(name="browser", routers=[routes])
    app = Composition(
        features=[feature],
        errors=ErrorOptions(type_base="https://api.example.test/problems"),
    ).build(FastAPI())

    document = export_contracts(
        app,
        kinds=["openrpc"],
        selection=ContractSelection(features=(feature,)) if select_feature else None,
    ).openrpc

    assert document is not None
    assert (
        document["methods"][0]["errors"][0]["x-canon-problem-type"]
        == "https://api.example.test/problems/missing"
    )
    assert document["x-rpckit-sockets"][0]["url"] == "{baseUrl}/frames"
    assert document["x-rpckit-sockets"][0]["name"] == "browser.frames"


@pytest.mark.parametrize(
    "kinds",
    [
        pytest.param([], id="empty"),
        pytest.param(["openapi", "openapi"], id="duplicate"),
        pytest.param([""], id="blank-name"),
        pytest.param([1], id="non-string"),
    ],
)
def test_export_rejects_invalid_selection(kinds: list) -> None:
    with pytest.raises(ValueError, match="unique"):
        export_contracts(FastAPI(), kinds=kinds)
