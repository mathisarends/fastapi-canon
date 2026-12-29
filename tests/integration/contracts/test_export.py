from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from dishka import Provider, Scope, provide
from fastapi import APIRouter, FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient

from fastapi_canon import (
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    Router,
    WebSocket,
    export_contracts,
    public as public_access,
)
from fastapi_canon.contracts import ContractSelection
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import Socket
from fastapi_canon.websockets.errors import ProtocolDefinitionError


def test_export_resolves_generated_params_names_across_mounted_namespaces() -> None:  # noqa: C901 -- one scenario with shared setup
    def tasks(namespace: str) -> Router:
        router = Router(requires=public_access, namespace=f"{namespace}.tasks")

        @router.ws.stream()
        async def watch(limit: int) -> AsyncIterator[int]:
            yield limit

        return router

    def dotted(path: str) -> Router:
        router = Router(
            namespace="draft.team",
            websocket=WebSocket(path, requires=public_access),
            include=[tasks("draft.team")],
        )

        @router.ws.method(requires=public_access, name="tasks.rename")
        async def rename_title(title: str) -> str:
            return title

        return router

    def underscored(path: str) -> Router:
        router = Router(
            namespace="draft_team",
            websocket=WebSocket(path, requires=public_access),
            include=[tasks("draft_team")],
        )

        @router.ws.method(requires=public_access, name="tasks.rename")
        async def rename_number(number: int) -> int:
            return number

        return router

    def published(path: str) -> Router:
        router = Router(
            namespace="published", websocket=WebSocket(path, requires=public_access)
        )

        @router.ws.method(requires=public_access)
        async def archive(force: bool) -> bool:
            return force

        return router

    def export(*routers: Callable[[str], Router]) -> dict[str, Any]:
        paths = ("/first", "/second", "/published")
        drafts = Feature(
            name="drafts",
            routers=[router(path) for router, path in zip(routers, paths, strict=True)],
        )
        app = Composition(features=[drafts]).build(FastAPI())
        document = export_contracts(app).openrpc
        assert document is not None
        return document

    document = export(dotted, underscored, published)
    reordered = export(underscored, dotted, published)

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
        params = method["x-canon-params-schema"]
        schema = schemas[params["$ref"].rsplit("/", 1)[1]]
        request = schemas[method["x-canon-request-schema"]["$ref"].rsplit("/", 1)[1]]
        assert schema["required"] == [field]
        assert schema["properties"][field]["type"] == field_type
        assert request["properties"]["method"]["const"] == name
        assert request["properties"]["params"] == params
    assert methods["published.archive"]["x-canon-params-schema"] == {
        "$ref": "#/components/schemas/PublishedArchiveParams"
    }
    streams = document["x-canon-streams"]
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


def test_export_matches_registered_http_sse_and_websocket_paths() -> None:
    websocket = Router(
        requires=public_access,
        namespace="control",
        websocket=WebSocket("/control", name="control"),
    )

    @websocket.ws.method(requires=public_access)
    async def ping() -> str:
        return "pong"

    @websocket.stream("/frames", media_type="image/jpeg")
    async def frames() -> AsyncIterator[bytes]:
        yield b"frame"

    http = Router(requires=public_access)

    @http.get("/status", operation_id="tunnel.status")
    async def status() -> str:
        return "ok"

    @http.get(
        "/events", response_class=EventSourceResponse, operation_id="tunnel.events"
    )
    async def events() -> AsyncIterator[str]:
        yield "ready"

    parent = APIRouter(prefix="/projects/{projectId}/sessions/{sessionId}")
    parent.include_router(websocket)
    parent.include_router(http)
    tunnel = Feature(name="tunnel", routers=[parent])
    app = Composition(prefix="/api/v1", features=[tunnel]).build(
        FastAPI(title="Browser tunnel")
    )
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
        contracts.openrpc["x-canon-binary-streams"][0]["url"]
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


def test_export_omits_websockets_that_are_not_installed() -> None:
    public = Router(
        namespace="public", websocket=WebSocket("/ws", requires=public_access)
    )
    private = Router(
        namespace="private", websocket=WebSocket("/private", requires=public_access)
    )

    @public.ws.method(requires=public_access)
    async def ping() -> str:
        return "pong"

    @private.ws.method(requires=public_access)
    async def secret() -> str:
        return "private"

    installed = Feature(name="public", routers=[public])
    omitted = Feature(name="private", routers=[private])
    app = Composition(prefix="/api", features=[installed]).build(FastAPI())

    document = export_contracts(app, kinds=["openrpc"]).openrpc

    assert document is not None
    assert [method["name"] for method in document["methods"]] == ["public.ping"]
    assert [server["url"] for server in document["servers"]] == ["{baseUrl}/api/ws"]
    assert len(omitted.routers[0].routes) == 1


def test_export_reads_mounted_subapplications() -> None:
    routes = Router(
        namespace="custom",
        websocket=WebSocket("/ws", requires=public_access, name="custom"),
    )

    @routes.ws.method(requires=public_access)
    async def ping() -> None:
        return None

    custom = Feature(name="custom", routers=[routes])
    child = Composition(prefix="/v1", features=[custom]).build(FastAPI())
    app = FastAPI()
    app.mount("/backend", child)

    document = export_contracts(app, kinds=["openrpc"]).openrpc

    assert document is not None
    assert document["servers"][0]["url"] == "{baseUrl}/backend/v1/ws"


def test_export_disambiguates_default_websocket_names_using_mount_prefixes() -> None:
    mounts: list[APIRouter] = []

    for namespace, explicit_name in (
        ("tasks", None),
        ("users", None),
        ("health", "probe"),
    ):
        router = Router(
            namespace=namespace,
            websocket=WebSocket("/ws", requires=public_access, name=explicit_name),
        )

        @router.ws.method(requires=public_access)
        async def ping() -> str:
            return "pong"

        mount = APIRouter(prefix=f"/{namespace}")
        mount.include_router(router)
        mounts.append(mount)

    app = Composition(features=[Feature(name="probes", routers=mounts)]).build(
        FastAPI()
    )
    document = export_contracts(app, kinds=["openrpc"]).openrpc
    assert document is not None
    assert {
        method["name"]: (method["servers"][0]["name"], method["servers"][0]["url"])
        for method in document["methods"]
    } == {
        "tasks.ping": ("websocket_tasks_ws", "{baseUrl}/tasks/ws"),
        "users.ping": ("websocket_users_ws", "{baseUrl}/users/ws"),
        "health.ping": ("probe", "{baseUrl}/health/ws"),
    }


def test_export_rejects_ambiguous_multiple_mounts_with_both_paths() -> None:
    router = Router(
        namespace="jobs",
        websocket=WebSocket("/ws", requires=public_access, name="jobs"),
    )

    @router.ws.method(requires=public_access)
    async def ping() -> None:
        return None

    mounts = [APIRouter(prefix="/v1"), APIRouter(prefix="/v2")]
    for mount in mounts:
        mount.include_router(router)
    app = Composition(features=[Feature(name="jobs", routers=mounts)]).build(FastAPI())

    with pytest.raises(ProtocolDefinitionError, match="'/v1/ws' and '/v2/ws'"):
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
    routes = Router(
        requires=public_access,
        namespace="browser",
        websocket=WebSocket("/control", name="control"),
    )

    @routes.ws.method(requires=public_access, raises=[missing])
    async def open() -> None:
        raise Missing

    @routes.socket("/frames")
    async def frames(socket: Inject[Socket]) -> None:
        await socket.close()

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
    assert document["x-canon-sockets"][0]["url"] == "{baseUrl}/frames"
    assert document["x-canon-sockets"][0]["name"] == "browser.frames"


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
    with pytest.raises(ConfigurationError, match="unique"):
        export_contracts(FastAPI(), kinds=kinds)
