import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

import pytest
from dishka import Provider, Scope, provide
from fastapi import Depends, FastAPI, Path
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import AliasChoices, AliasPath, BaseModel
from starlette.testclient import WebSocketDenialResponse
from starlette.types import Message

from fastapi_canon import (
    CanonResponse,
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    export_contracts,
)
from fastapi_canon.errors import (
    ConfigurationError,
    FeatureConfigurationError,
    ResponseConfigurationError,
)
from fastapi_canon.websockets import (
    CanonWebSocketRouter,
    Connection,
    WebSocket,
    WebSocketNamespace,
)


class Rename(BaseModel):
    title: str


class MissingProject(Exception):
    pass


class ProjectPath(BaseModel):
    project_id: UUID


class Store:
    def __init__(self, identifier: int) -> None:
        self.identifier = identifier


MISSING_PROJECT = Error(
    error=MissingProject, status=404, code="project_missing", title="Missing"
)


def projects_app(
    feature_first: bool, declare: Callable[[Router], None]
) -> tuple[Feature, FastAPI]:
    router = Router()
    early = Feature(name="projects", routers=[router]) if feature_first else None
    declare(router)
    feature = early or Feature(name="projects", routers=[router])
    return feature, Composition(features=[feature]).build(FastAPI())


@pytest.mark.parametrize("feature_first", [False, True])
def test_feature_collects_errors_from_http_routes_declared_after_it(
    feature_first: bool,
) -> None:
    def declare(router: Router) -> None:
        @router.get("/project", raises=[MISSING_PROJECT])
        async def project() -> None:
            raise MissingProject("Private storage details")

    feature, app = projects_app(feature_first, declare)
    assert tuple(feature.error_registry or ()) == (MISSING_PROJECT,)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/project")
    assert response.status_code == 404
    assert response.json()["code"] == "project_missing"
    assert "Private" not in response.text


@pytest.mark.parametrize("feature_first", [False, True])
def test_feature_collects_errors_from_sse_routes_declared_after_it(
    feature_first: bool,
) -> None:
    def declare(router: Router) -> None:
        @router.get(
            "/project", response_class=EventSourceResponse, raises=[MISSING_PROJECT]
        )
        async def events() -> AsyncIterator[int]:
            raise MissingProject("Private stream details")
            yield 1  # pragma: no cover

    feature, app = projects_app(feature_first, declare)
    assert tuple(feature.error_registry or ()) == (MISSING_PROJECT,)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/project")
    payload = json.loads(response.text.split("data: ", 1)[1].splitlines()[0])
    assert payload["code"] == "project_missing"
    assert "Private" not in json.dumps(payload)


@pytest.mark.parametrize("feature_first", [False, True])
def test_feature_collects_errors_from_rpc_methods_declared_after_it(
    feature_first: bool,
) -> None:
    def declare(router: Router) -> None:
        channel = WebSocket("/project")

        @channel.method(raises=[MISSING_PROJECT])
        async def project() -> None:
            raise MissingProject("Private RPC details")

        router.include_websocket(channel)

    feature, app = projects_app(feature_first, declare)
    assert tuple(feature.error_registry or ()) == (MISSING_PROJECT,)
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        client.websocket_connect("/project") as socket,
    ):
        socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "project"})
        payload = socket.receive_json()["error"]["data"]["problem"]
    assert payload["code"] == "project_missing"
    assert "Private" not in json.dumps(payload)


@pytest.mark.parametrize("scope", [Scope.APP, Scope.SESSION, Scope.REQUEST])
def test_composed_channels_resolve_services_and_close_their_scopes(
    scope: Scope,
) -> None:
    opened: list[int] = []
    closed: list[int] = []

    class Stores(Provider):
        @provide(scope=scope)
        async def store(self) -> AsyncIterator[Store]:
            identifier = len(opened) + 1
            opened.append(identifier)
            try:
                yield Store(identifier)
            finally:
                closed.append(identifier)

    channel = WebSocket("/session")

    @channel.method("read")
    async def read(store: Inject[Store]) -> int:
        return store.identifier

    router = Router()
    router.include_websocket(channel)
    composition = Composition(
        features=[Feature(name="stores", routers=[router], providers=[Stores()])]
    )
    app = FastAPI()
    assert not composition.check(app).has_errors
    assert opened == closed == []
    composition.build(app)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            async with _connection(app, "/session") as (incoming, outgoing):
                await _send(incoming, 1, "read")
                assert (await _receive(outgoing))["result"] == 1
                assert closed == ([1] if scope is Scope.REQUEST else [])
                await _send(incoming, 2, "read")
                assert (await _receive(outgoing))["result"] == (
                    2 if scope is Scope.REQUEST else 1
                )
            assert closed == ([] if scope is Scope.APP else opened)

    asyncio.run(scenario())
    assert opened == closed == ([1, 2] if scope is Scope.REQUEST else [1])


@pytest.mark.parametrize("include_provider", [False, True])
def test_composed_channels_preserve_an_explicit_resolver(
    include_provider: bool,
) -> None:
    class Stores(Provider):
        @provide(scope=Scope.APP)
        def store(self) -> Store:
            return Store(1)

    async def resolve(dependency: type[Any]) -> Store:
        assert dependency is Store
        return Store(42)

    channel = WebSocketNamespace()

    @channel.method("read")
    async def read(store: Inject[Store]) -> int:
        return store.identifier

    router = CanonWebSocketRouter("/session", namespaces=[channel], resolver=resolve)
    composition = Composition(
        features=[
            Feature(
                name="stores",
                routers=[router],
                providers=[Stores()] if include_provider else [],
            )
        ]
    )
    app = FastAPI()
    report = composition.check(app)
    assert not report.has_errors
    assert any(
        check.name.startswith("rpc.method_dependencies:") and check.status == "skipped"
        for check in report.checks
    )
    composition.build(app)

    async def scenario() -> int:
        async with (
            app.router.lifespan_context(app),
            _connection(app, "/session") as (incoming, outgoing),
        ):
            await _send(incoming, 1, "read")
            return (await _receive(outgoing))["result"]

    assert asyncio.run(scenario()) == 42


def test_rpc_preflight_accepts_context_and_hook_values_without_providers() -> None:
    events: list[str] = []

    async def store_hook() -> Store:
        events.append("hook")
        return Store(42)

    async def context(store: Inject[Store]) -> Rename:
        events.append("context")
        return Rename(title=str(store.identifier))

    channel = WebSocketNamespace()

    @channel.method("read")
    async def read(
        store: Inject[Store], data: Inject[Rename], connection: Inject[Connection]
    ) -> str:
        return f"{store.identifier}:{data.title}:{connection.path}"

    router = CanonWebSocketRouter(
        "/session", namespaces=[channel], context=context, hooks=(store_hook,)
    )
    composition = Composition(features=[Feature(name="stores", routers=[router])])
    app = FastAPI()
    report = composition.check(app)
    assert report.complete and not report.has_errors
    composition.build(app)
    assert events == []

    async def scenario() -> str:
        async with (
            app.router.lifespan_context(app),
            _connection(app, "/session") as (incoming, outgoing),
        ):
            await _send(incoming, 1, "read")
            return str((await _receive(outgoing))["result"])

    assert asyncio.run(scenario()) == "42:42:/session"
    assert events == ["hook", "context"]


def test_nested_routers_preserve_order_contracts_and_composition_prefix() -> None:
    fixed = Router()
    variable = Router()
    fixed.get("/me", operation_id="current_user")(lambda: "current")
    variable.get("/{name}", operation_id="by_name")(lambda name: name)
    users = Router(prefix="/users")
    users.include_routers(fixed, variable, tags=["lookup"])
    app_routes = Router(include=[users], tags=["public"])
    composition = Composition(
        prefix="/api/v1", features=[Feature(name="people", routers=[app_routes])]
    )
    app = composition.for_test(features=["people"]).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/api/v1/users/me").json() == "current"
        assert client.get("/api/v1/users/sam").json() == "sam"
        assert client.get("/users/me").status_code == 404
    operation = app.openapi()["paths"]["/api/v1/users/{name}"]["get"]
    assert operation["operationId"] == "by_name"
    assert operation["tags"] == ["public", "lookup"]


@pytest.mark.parametrize("prefix", ["api", "/api/", "/"])
def test_invalid_composition_prefix(prefix: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="prefix"):
        Composition(prefix=prefix)


def test_composition_rejects_competing_router_configuration() -> None:
    with pytest.raises(FeatureConfigurationError, match="prefix or router_factory"):
        Composition(prefix="/api", router_factory=Router)


def test_composed_channels_share_one_connection_and_keep_path_context() -> None:
    session = WebSocket("/{project_id}/session")
    projects = session.namespace("projects")
    tasks = session.namespace("tasks")

    @projects.method("rename")
    async def rename(title: str, project_id: Annotated[int, Path()]) -> str:
        return f"{project_id}: {title}"

    @tasks.method("create")
    async def create() -> str:
        return "created"

    router = Router(prefix="/projects")
    router.include_websocket(session)
    app = Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )

    async def scenario() -> tuple[str, str]:
        async with _connection(app, "/projects/42/session") as (incoming, outgoing):
            await _send(incoming, 1, "projects.rename", {"title": "Updated"})
            renamed = await _receive(outgoing)
            assert renamed == {
                "jsonrpc": "2.0",
                "id": 1,
                "result": "42: Updated",
            }
            await _send(incoming, 2, "tasks.create")
            created = await _receive(outgoing)
            assert created == {
                "jsonrpc": "2.0",
                "id": 2,
                "result": "created",
            }
            return renamed["result"], created["result"]

    assert asyncio.run(scenario()) == ("42: Updated", "created")


def test_mounting_snapshots_and_reuses_a_channel_at_different_paths() -> None:
    source = WebSocketNamespace("tasks")

    @source.method("first")
    async def first() -> str:
        return "first"

    router = Router()
    router.include_websocket(WebSocket("/first", namespaces=[source]))

    @source.method("later")
    async def later() -> str:
        return "later"

    router.include_websocket(WebSocket("/second", namespaces=[source]))
    app = FastAPI()
    app.include_router(router)

    async def scenario() -> tuple[dict[str, Any], dict[str, Any]]:
        async with _connection(app, "/first") as (incoming, outgoing):
            await _send(incoming, 1, "tasks.later")
            first_reply = await _receive(outgoing)
        async with _connection(app, "/second") as (incoming, outgoing):
            await _send(incoming, 2, "tasks.later")
            return first_reply, await _receive(outgoing)

    first_reply, second_reply = asyncio.run(scenario())
    assert first_reply["error"]["code"] == -32601
    assert second_reply["result"] == "later"


@pytest.mark.parametrize("include_prefix", [False, True])
def test_typed_channel_paths_include_the_router_prefix(include_prefix: bool) -> None:
    channel = WebSocket("/session")

    @channel.method("read")
    async def read(project_id: Annotated[UUID, Path()]) -> UUID:
        return project_id

    prefix = "/projects/{project_id}"
    router = Router(prefix="" if include_prefix else prefix)
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router, prefix=prefix if include_prefix else "")
    project_id = "43fcb13b-d963-4a25-9bd1-e14114124378"

    async def scenario() -> str:
        async with _connection(app, f"/projects/{project_id}/session") as (
            incoming,
            outgoing,
        ):
            await _send(incoming, 1, "read")
            return (await _receive(outgoing))["result"]

    assert asyncio.run(scenario()) == project_id


def test_nested_channel_errors_are_collected_and_do_not_close_the_connection() -> None:
    missing = Error(
        error=MissingProject,
        status=404,
        code="project_missing",
        title="Project missing",
    )
    projects = WebSocketNamespace("projects")

    @projects.method("read", raises=[missing])
    async def read() -> None:
        raise MissingProject("private database context")

    @projects.method("ping")
    async def ping() -> str:
        return "pong"

    session = WebSocket("/session", namespaces=[projects])
    router = Router()
    router.include_websocket(session)
    parent = Router(prefix="/api")
    parent.include_router(router)
    app = Composition(features=[Feature(name="projects", routers=[parent])]).build(
        FastAPI()
    )

    async def scenario() -> str:
        async with _connection(app, "/api/session") as (incoming, outgoing):
            await _send(incoming, 1, "projects.read")
            error = (await _receive(outgoing))["error"]
            assert error["data"]["problem"] == {
                "type": "urn:fastapi-canon:problem/project_missing",
                "title": "Project missing",
                "code": "project_missing",
            }
            assert "private" not in json.dumps(error)
            await _send(incoming, 2, "projects.ping")
            return (await _receive(outgoing))["result"]

    assert asyncio.run(scenario()) == "pong"


def test_message_stream_cancel_keeps_methods_available_and_cleans_up() -> None:
    cleaned = asyncio.Event()
    projects = WebSocketNamespace("projects")

    @projects.stream("events")
    async def events() -> AsyncIterator[str]:
        try:
            yield "updated"
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    @projects.method("ping")
    async def ping() -> str:
        return "pong"

    session = WebSocket("/session", namespaces=[projects])
    router = Router()
    router.include_websocket(session)
    app = FastAPI()
    app.include_router(router)

    async def scenario() -> str:
        async with _connection(app, "/session") as (incoming, outgoing):
            await _send(incoming, 1, "projects.events.open")
            stream_id = (await _receive(outgoing))["result"]["streamId"]
            assert (await _receive(outgoing))["params"] == {
                "streamId": stream_id,
                "payload": "updated",
            }
            await _send(incoming, 2, "projects.events.cancel", {"streamId": stream_id})
            assert await _receive(outgoing) == {
                "jsonrpc": "2.0",
                "id": 2,
                "result": None,
            }
            assert cleaned.is_set()
            await _send(incoming, 3, "projects.ping")
            return (await _receive(outgoing))["result"]

    assert asyncio.run(scenario()) == "pong"
    assert cleaned.is_set()


def test_disconnect_closes_an_active_message_stream() -> None:
    cleaned = asyncio.Event()
    channel = WebSocket("/session")

    @channel.stream("events")
    async def events() -> AsyncIterator[str]:
        try:
            yield "ready"
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    router = Router()
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router)

    async def scenario() -> None:
        async with _connection(app, "/session") as (incoming, outgoing):
            await _send(incoming, 1, "events.open")
            assert "streamId" in (await _receive(outgoing))["result"]
            assert (await _receive(outgoing))["params"]["payload"] == "ready"
        assert cleaned.is_set()

    asyncio.run(scenario())
    assert cleaned.is_set()


def test_router_and_mount_dependencies_run_once_before_accept() -> None:
    calls: list[str] = []

    async def authorize(project_id: str) -> None:
        calls.append(project_id)

    router = Router(prefix="/projects", dependencies=[Depends(authorize)])
    router.include_websocket(
        WebSocket("/{project_id}/session", dependencies=[Depends(authorize)]),
    )
    app = FastAPI()
    app.include_router(router)

    async def scenario() -> tuple[str, ...]:
        async with _connection(app, "/projects/42/session"):
            return tuple(calls)

    assert asyncio.run(scenario()) == ("42",)


def test_methods_execute_concurrently_on_the_same_connection() -> None:
    channel = WebSocket("/session")
    entered = asyncio.Event()
    release = asyncio.Event()

    @channel.method("slow")
    async def slow() -> str:
        entered.set()
        await release.wait()
        return "slow finished"

    @channel.method("fast")
    async def fast() -> str:
        release.set()
        return "fast finished"

    router = Router()
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router)

    async def scenario() -> dict[int, str]:
        async with _connection(app, "/session") as (incoming, outgoing):
            await _send(incoming, 1, "slow")
            await asyncio.wait_for(entered.wait(), timeout=2)
            await _send(incoming, 2, "fast")
            first = await _receive(outgoing)
            second = await _receive(outgoing)
            return {first["id"]: first["result"], second["id"]: second["result"]}

    assert asyncio.run(scenario()) == {1: "slow finished", 2: "fast finished"}


def test_sse_serializes_events_and_sends_terminal_completion() -> None:
    router = Router(prefix="/projects")

    @router.get("/health")
    async def health() -> str:
        return "ok"

    @router.get(
        "/{project_id}/events",
        response_class=EventSourceResponse,
        operation_id="project_events",
    )
    async def events(project_id: str) -> AsyncIterator[Rename]:
        yield Rename(title=project_id)

    app = Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/projects/health").json() == "ok"
        response = client.get("/projects/42/events")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert 'data: {"title":"42"}' in response.text
    assert "event: canon.complete" in response.text
    assert (
        app.openapi()["paths"]["/projects/{project_id}/events"]["get"][
            "x-canon-stream"
        ]["completeEvent"]
        == "canon.complete"
    )


def test_sse_raises_registers_terminal_errors() -> None:
    missing = Error(
        error=MissingProject,
        status=404,
        code="project_missing",
        title="Project missing",
    )
    router = Router()

    @router.get("/events", response_class=EventSourceResponse, raises=[missing])
    async def events() -> AsyncIterator[str]:
        yield "first"
        raise MissingProject("private failure")

    app = Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        response = client.get("/events")
    assert "event: canon.problem" in response.text
    problem_frame = response.text.split("event: canon.problem\n", 1)[1]
    problem = json.loads(problem_frame.split("data: ", 1)[1].split("\n", 1)[0])
    assert problem["code"] == "project_missing"
    assert "canon.complete" not in response.text
    assert "private failure" not in response.text


def test_post_stream_keeps_its_event_source_response_subclass() -> None:
    class Utf8EventSource(EventSourceResponse):
        media_type = "text/event-stream; charset=utf-8"

    router = Router()

    @router.post("/renames", response_class=Utf8EventSource)
    async def renames(request: Rename) -> AsyncIterator[Rename | ServerSentEvent]:
        yield ServerSentEvent(data=request, event="renamed", id="1")

    app = Composition(features=[Feature(name="projects", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        response = client.post("/renames", json={"title": "Roadmap"})
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert 'event: renamed\ndata: {"title":"Roadmap"}\nid: 1' in response.text
    assert "event: canon.complete" in response.text
    operation = app.openapi()["paths"]["/renames"]["post"]
    assert "x-canon-stream" in operation
    stream = operation["responses"]["200"]["content"]["text/event-stream"]
    frame = stream["itemSchema"]["oneOf"][0]
    assert frame["properties"]["data"]["contentSchema"] == {
        "$ref": "#/components/schemas/Rename"
    }


async def _raw_events() -> AsyncIterator[ServerSentEvent]:
    yield ServerSentEvent(data="untyped")


async def _titles() -> AsyncIterator[str]:
    yield "title"


@pytest.mark.parametrize(
    ("endpoint", "options", "error", "message"),
    [
        (_raw_events, {}, TypeError, "concrete JSON event type"),
        (
            _titles,
            {"response": CanonResponse.sse()},
            ResponseConfigurationError,
            "remove response=",
        ),
    ],
)
def test_streams_reject_untyped_events_and_response_declarations(
    endpoint: Callable[..., Any],
    options: dict[str, Any],
    error: type[Exception],
    message: str,
) -> None:
    router = Router()

    with pytest.raises(error, match=message):
        router.get("/events", response_class=EventSourceResponse, **options)(endpoint)
    assert router.routes == []


def test_binary_streams_and_typed_sockets_are_declared_on_the_router() -> None:
    class Stores(Provider):
        @provide(scope=Scope.REQUEST)
        def store(self) -> Store:
            return Store(3)

    router = Router(prefix="/projects", namespace="projects")

    @router.stream("/{project_id}/preview", content_type="image/jpeg")
    async def preview(project_id: int, store: Inject[Store]) -> AsyncIterator[bytes]:
        yield f"{project_id}:{store.identifier}".encode()

    @router.socket("/{project_id}/rename")
    async def rename(message: Rename, store: Inject[Store]) -> Rename:
        return Rename(title=f"{message.title} ({store.identifier})")

    app = Composition(
        features=[Feature(name="projects", routers=[router], providers=[Stores()])]
    ).build(FastAPI())

    with TestClient(app) as client:
        with client.websocket_connect("/projects/7/preview") as socket:
            assert socket.receive_bytes() == b"7:3"
        with client.websocket_connect("/projects/7/rename") as socket:
            socket.send_json({"title": "Draft"})
            assert socket.receive_json() == {"title": "Draft (3)"}
    document = export_contracts(app, kinds=("openrpc",)).documents["openrpc"]
    assert [
        (stream["name"], stream["url"], stream["contentType"])
        for stream in document["x-canon-binary-streams"]
    ] == [("projects.preview", "{baseUrl}/projects/{project_id}/preview", "image/jpeg")]
    assert [
        (socket["name"], socket["url"]) for socket in document["x-canon-sockets"]
    ] == [("projects.rename", "{baseUrl}/projects/{project_id}/rename")]


def test_channels_with_streams_or_sockets_point_to_router_declarations() -> None:
    channel = WebSocket("/media", default_namespace="media")

    @channel.stream(content_type="application/octet-stream")
    async def preview() -> AsyncIterator[bytes]:
        yield b""

    router = Router()
    with pytest.raises(ConfigurationError, match=r"@router.stream"):
        router.include_websocket(channel)
    assert router.routes == []


def test_duplicate_websocket_paths_fail_before_mutating_routes() -> None:
    router = Router(prefix="/projects")

    @router.websocket("/{project_id}/session")
    async def raw(websocket: FastAPIWebSocket) -> None:
        await websocket.accept()

    routes = tuple(router.routes)
    with pytest.raises(ConfigurationError, match="Duplicate WebSocket path"):
        router.include_websocket(WebSocket("/{other_id}/session"))
    assert tuple(router.routes) == routes


def test_separate_websocket_urls_and_shared_http_urls_remain_reachable() -> None:
    first = Router()
    second = Router()
    first.get("/one", operation_id="http.one")(lambda: "http")
    channel = WebSocket("/one")

    @channel.method("read")
    async def read() -> str:
        return "rpc"

    first.include_websocket(channel)

    @second.websocket("/two")
    async def native(websocket: FastAPIWebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("native")
        await websocket.receive()

    composition = Composition(
        features=[
            Feature(name="one", routers=[first]),
            Feature(name="two", routers=[second]),
        ]
    )
    app = composition.build(FastAPI())

    async def scenario() -> None:
        async with asyncio.timeout(5), app.router.lifespan_context(app):
            async with _connection(app, "/one") as (incoming, outgoing):
                await _send(incoming, 1, "read")
                assert (await _receive(outgoing))["result"] == "rpc"
            async with _connection(app, "/two") as (_, outgoing):
                assert (await outgoing.get())["text"] == "native"
            async with AsyncClient(
                transport=ASGITransport(app), base_url="http://test", timeout=5
            ) as client:
                assert (await client.get("/one")).json() == "http"

    asyncio.run(scenario())
    assert not composition.check(app).has_errors


@asynccontextmanager
async def _connection(
    app: FastAPI, path: str, subprotocols: list[str] | None = None
) -> AsyncIterator[tuple[asyncio.Queue[Message], asyncio.Queue[Message]]]:
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    outgoing: asyncio.Queue[Message] = asyncio.Queue()
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "subprotocols": subprotocols or [],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "state": {},
        "extensions": {"websocket.http.response": {}},
    }
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
    try:
        async with asyncio.timeout(5):
            await incoming.put({"type": "websocket.connect"})
            assert (await outgoing.get())["type"] == "websocket.accept"
            yield incoming, outgoing
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)


async def _send(
    incoming: asyncio.Queue[Message],
    request_id: int,
    method: str,
    params: dict[str, Any] | None = None,
) -> None:
    await incoming.put(
        {
            "type": "websocket.receive",
            "text": json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                }
            ),
        }
    )


async def _receive(outgoing: asyncio.Queue[Message]) -> Any:
    message = await outgoing.get()
    assert message["type"] == "websocket.send", message
    return json.loads(message["text"])


async def test_channel_path_parameters_are_validated_before_accepting() -> None:
    channel = WebSocket("/{project_id}/session", default_namespace="projects")

    @channel.method()
    async def read(project_id: Annotated[int, Path(gt=0)]) -> int:
        return project_id

    @channel.method()
    async def write(
        project_id: Annotated[
            int, Path(alias="id", validation_alias="project_id", gt=0)
        ],
    ) -> int:
        return project_id

    router = Router(prefix="/projects")
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        for value in ("not-a-number", "0"):
            with (
                pytest.raises(WebSocketDenialResponse) as denied,
                client.websocket_connect(f"/projects/{value}/session"),
            ):
                pass
            assert denied.value.status_code == 404

    async with (
        app.router.lifespan_context(app),
        _connection(app, "/projects/1/session") as (incoming, outgoing),
    ):
        await _send(incoming, 1, "projects.read")
        await _send(incoming, 2, "projects.write")
        first = await _receive(outgoing)
        second = await _receive(outgoing)
        assert {first["id"]: first["result"], second["id"]: second["result"]} == {
            1: 1,
            2: 1,
        }


@pytest.mark.parametrize(
    "validation_alias",
    [None, AliasChoices("legacy", "projectId")],
    ids=["alias", "alias-choices"],
)
async def test_channel_reads_aliased_path_parameters_from_the_mounted_url(
    validation_alias: AliasChoices | None,
) -> None:
    channel = WebSocket("/rpc", default_namespace="projects")
    parameter = Path(alias="projectId", validation_alias=validation_alias, gt=0)

    @channel.method()
    async def read(project_id: Annotated[int, parameter]) -> int:
        return project_id

    @channel.method()
    async def count(project_key: Annotated[int, parameter]) -> int:
        return project_key + 1

    router = Router()
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router, prefix="/projects/{projectId}")

    async with _connection(app, "/projects/42/rpc") as (incoming, outgoing):
        await _send(incoming, 1, "projects.read")
        await _send(incoming, 2, "projects.count")
        first = await _receive(outgoing)
        second = await _receive(outgoing)
        assert {first["id"]: first["result"], second["id"]: second["result"]} == {
            1: 42,
            2: 43,
        }

    document = export_contracts(app, kinds=["openrpc"]).openrpc
    assert document is not None
    assert document["servers"][0]["url"].endswith("/projects/{projectId}/rpc")


def test_channel_rejects_nested_alias_for_a_url_path_parameter() -> None:
    channel = WebSocket("/projects/{project}/rpc", default_namespace="projects")
    parameter = Path(validation_alias=AliasPath("project", "id"))

    @channel.method()
    async def read(project_id: Annotated[int, parameter]) -> int:
        return project_id

    with pytest.raises(ConfigurationError, match=r"project_id.*flat"):
        Router().include_websocket(channel)


def test_export_rejects_rpc_path_parameters_missing_from_the_mount() -> None:
    channel = WebSocket("/session", default_namespace="projects")

    @channel.method()
    async def read(project_id: Annotated[int, Path()]) -> int:
        return project_id

    router = Router()
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router, prefix="/projects")
    with pytest.raises(ConfigurationError, match=r"'project_id'.*'/projects/session'"):
        export_contracts(app, kinds=["openrpc"])


def test_channel_rejects_conflicting_path_parameter_types() -> None:
    channel = WebSocket("/{project_id}/session", default_namespace="projects")

    @channel.method()
    async def read(project_id: Annotated[int, Path()]) -> str:
        return str(project_id)

    @channel.method()
    async def write(project_id: Annotated[str, Path()]) -> str:
        return str(project_id)

    router = Router()
    with pytest.raises(ConfigurationError, match="different types"):
        router.include_websocket(channel)
    assert router.routes == []


@pytest.mark.parametrize(("first_alias", "second_alias"), [(None, "id"), ("id", None)])
def test_channel_rejects_conflicting_path_validation_aliases(
    first_alias: str | None, second_alias: str | None
) -> None:
    channel = WebSocket("/{project_id}/rpc", default_namespace="projects")

    @channel.method()
    async def read(
        project_id: Annotated[int, Path(validation_alias=first_alias)],
    ) -> int:
        return project_id

    @channel.method()
    async def write(project_id: Annotated[int, Path(alias=second_alias)]) -> int:
        return project_id

    router = Router()
    with pytest.raises(
        ConfigurationError,
        match=r"projects\.read and projects\.write declare path parameter "
        r"'project_id' with different input aliases",
    ):
        router.include_websocket(channel)
    assert router.routes == []


def test_channel_rejects_conflicting_path_constraints() -> None:
    channel = WebSocket("/{project_id}/rpc", default_namespace="projects")

    @channel.method()
    async def read(project_id: Annotated[int, Path()]) -> int:
        return project_id

    @channel.method()
    async def write(project_id: Annotated[int, Path(gt=0)]) -> int:
        return project_id

    router = Router()
    with pytest.raises(ConfigurationError, match="different constraints"):
        router.include_websocket(channel)
    assert router.routes == []


def test_channel_rejects_conflicting_constraints_for_a_shared_alias() -> None:
    channel = WebSocket("/{projectId}/rpc", default_namespace="projects")

    @channel.method()
    async def read(project_id: Annotated[int, Path(alias="projectId")]) -> int:
        return project_id

    @channel.method()
    async def write(project_key: Annotated[int, Path(alias="projectId", gt=0)]) -> int:
        return project_key

    router = Router()
    with pytest.raises(
        ConfigurationError, match="'projectId' with different constraints"
    ):
        router.include_websocket(channel)
    assert router.routes == []


async def test_default_and_explicit_namespaces_share_one_connection() -> None:
    socket = WebSocket("/ws", default_namespace="tasks")
    projects = socket.namespace("projects")
    opened = 0

    @socket.method()
    async def complete() -> int:
        return opened

    @socket.stream()
    async def history() -> AsyncIterator[Rename]:
        nonlocal opened
        opened += 1
        yield Rename(title="done")

    @projects.method()
    async def rename(title: str) -> str:
        return title

    app = Composition(
        prefix="/api", features=[Feature(name="workspace", sockets=[socket])]
    ).build(FastAPI())

    async with _connection(app, "/api/ws") as (incoming, outgoing):
        await _send(incoming, 1, "tasks.complete")
        assert (await _receive(outgoing))["result"] == 0
        await _send(incoming, 2, "tasks.history.open")
        stream_id = (await _receive(outgoing))["result"]["streamId"]
        assert (await _receive(outgoing))["params"] == {
            "streamId": stream_id,
            "payload": {"title": "done"},
        }
        assert (await _receive(outgoing))["params"] == {
            "streamId": stream_id,
            "complete": True,
        }
        await _send(incoming, 3, "tasks.complete")
        assert (await _receive(outgoing))["result"] == 1
        await _send(incoming, 4, "projects.rename", {"title": "Updated"})
        assert await _receive(outgoing) == {
            "jsonrpc": "2.0",
            "id": 4,
            "result": "Updated",
        }


def test_dedicated_socket_receives_aliased_path_argument() -> None:
    router = Router()

    @router.socket("/echo")
    async def echo(
        message: str, project_id: Annotated[int, Path(alias="projectId")]
    ) -> str:
        return f"{project_id}:{message}"

    app = FastAPI()
    app.include_router(router, prefix="/projects/{projectId}")
    assert export_contracts(app, kinds=["openrpc"]).openrpc is not None
    with (
        TestClient(app) as client,
        client.websocket_connect("/projects/42/echo") as socket,
    ):
        socket.send_json("hello")
        assert socket.receive_json() == "42:hello"


def test_dedicated_stream_receives_aliased_path_argument() -> None:
    router = Router()

    @router.stream("/echo", content_type="application/octet-stream")
    async def frames(
        project_id: Annotated[int, Path(alias="projectId")],
    ) -> AsyncIterator[bytes]:
        yield bytes([project_id])

    app = FastAPI()
    app.include_router(router, prefix="/projects/{projectId}")
    assert export_contracts(app, kinds=["openrpc"]).openrpc is not None
    with (
        TestClient(app) as client,
        client.websocket_connect("/projects/42/echo") as socket,
    ):
        assert socket.receive_bytes() == bytes([42])


def test_message_stream_distinguishes_omitted_params_from_an_empty_object() -> None:
    class Page(BaseModel):
        size: int = 100

    channel = WebSocket("/pages")

    default_page = Page(size=10)

    @channel.stream()
    async def sizes(page: Page = default_page) -> AsyncIterator[int]:
        yield page.size

    router = Router()
    router.include_websocket(channel)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client, client.websocket_connect("/pages") as socket:
        for identifier, params, expected in [(1, {}, 10), (2, {"params": {}}, 100)]:
            socket.send_json(
                {"jsonrpc": "2.0", "method": "sizes.open", "id": identifier, **params}
            )
            stream_id = socket.receive_json()["result"]["streamId"]
            assert socket.receive_json()["params"] == {
                "streamId": stream_id,
                "payload": expected,
            }
            assert socket.receive_json()["params"]["complete"]
