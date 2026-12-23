from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from dishka import Provider, Scope, from_context, provide
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.testclient import WebSocketDenialResponse

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Gate,
    Inject,
    Router,
    Scoped,
    WebSocket,
    WebSocketNamespace,
    authenticated,
    gate,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import Socket


class LoginRequired(Exception):
    pass


class ProjectMissing(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Account:
    name: str


@dataclass(frozen=True, slots=True)
class Project:
    id: int
    owner: str


@dataclass(frozen=True, slots=True)
class Rename:
    project: Project
    actor: Account

    async def __call__(self) -> str:
        return f"{self.actor.name}/{self.project.id}"


class Projects:
    def __init__(self) -> None:
        self.opened: list[int] = []

    async def open(self, project_id: int, owner: str) -> Project:
        if project_id == 0:
            raise ProjectMissing
        self.opened.append(project_id)
        return Project(project_id, owner)


class Services(Provider):
    projects = provide(Projects, scope=Scope.APP)
    rename = provide(Rename, scope=Scope.REQUEST)


missing = Error(error=ProjectMissing, status=404, code="project_missing")


@authenticated(error=Error(error=LoginRequired, status=401, code="login_required"))
def signed_in(connection: HTTPConnection) -> Account:
    if "access" not in connection.cookies:
        raise LoginRequired
    return Account(connection.cookies["access"])


@gate(requires=signed_in, raises=[missing])
async def accessible_project(
    project_id: int, user: Inject[Account], projects: Inject[Projects]
) -> Project:
    return await projects.open(project_id, user.name)


@gate(requires=accessible_project)
def small(project: Inject[Project]) -> bool:
    return project.id < 100


@gate(requires=signed_in)
def other_project(user: Inject[Account]) -> Project:
    return Project(-1, user.name)


@gate
def broken() -> Project:
    wrong: Any = None
    return wrong


def test_http_and_sse_share_the_opened_project_with_gates_and_services() -> None:
    router = Router(prefix="/projects/{project_id}", requires=accessible_project)

    @router.get("", requires=small)
    async def get(project: Inject[Project], rename: Inject[Rename]) -> str:
        assert rename.project is project
        return await rename()

    @router.get("/events", response_class=EventSourceResponse)
    async def events(project: Inject[Project]) -> AsyncIterator[str]:
        yield f"project-{project.id}"

    app = _app(router)
    with _client(app) as client:
        assert client.get("/projects/7").json() == "ada/7"
        assert client.get("/projects/100").json()["code"] == "forbidden"
        assert "project-8" in client.get("/projects/8/events").text
        for path in ("/projects/0", "/projects/0/events"):
            denied = client.get(path)
            assert denied.status_code == 404
            assert denied.json()["code"] == "project_missing"
        projects = client.portal.call(app.state.dishka_container.get, Projects)
        assert projects.opened == [7, 100, 8]
    responses = app.openapi()["paths"]["/projects/{project_id}/events"]["get"][
        "responses"
    ]
    assert {"401", "404"} <= responses.keys()
    assert "403" not in responses


@pytest.mark.parametrize("kind", ["socket", "stream", "websocket"])
def test_connections_open_the_project_once_before_acceptance(kind: str) -> None:
    router = Router(prefix="/projects/{project_id}", requires=accessible_project)
    if kind == "socket":

        @router.socket("/live", requires=small)
        async def live(
            socket: Inject[Socket], project: Inject[Project], rename: Inject[Rename]
        ) -> None:
            assert rename.project is project
            await socket.send(await rename())

    elif kind == "stream":

        @router.stream("/live", requires=small)
        async def frames(
            project: Inject[Project], rename: Inject[Rename]
        ) -> AsyncIterator[bytes]:
            assert rename.project is project
            yield (await rename()).encode()

    else:
        channel = WebSocketNamespace()

        @channel.method()
        async def name(project: Inject[Project], rename: Inject[Rename]) -> str:
            assert rename.project is project
            return await rename()

        socket = WebSocket("/live", namespaces=[channel], requires=small)
        router.include_websocket(socket)

    app = _app(router)
    with _client(app) as client:
        for project_id, status in ((0, 404), (100, 403)):
            with (
                pytest.raises(WebSocketDenialResponse) as denied,
                client.websocket_connect(f"/projects/{project_id}/live"),
            ):
                pytest.fail("The handshake was accepted")
            assert denied.value.status_code == status
        with client.websocket_connect("/projects/7/live") as socket:
            if kind == "socket":
                received = socket.receive_text()
            elif kind == "stream":
                received = socket.receive_bytes().decode()
            else:
                _call(socket, 1, "name")
                received = _call(socket, 2, "name")["result"]
            assert received == "ada/7"
        projects = client.portal.call(app.state.dishka_container.get, Projects)
        assert projects.opened == [100, 7]


def test_websocket_calls_on_one_connection_receive_their_own_project() -> None:
    channel = WebSocketNamespace()

    @channel.method(requires=small)
    async def rename(
        project_id: int,
        project: Inject[Project],
        now: Inject[Rename],
        later: Inject[Scoped[Rename]],
    ) -> list[str]:
        assert now.project is project
        return [await now(), await later()]

    @channel.stream(requires=small)
    async def changes(
        project_id: int, project: Inject[Project], service: Inject[Rename]
    ) -> AsyncIterator[str]:
        assert service.project is project
        yield await service()

    endpoint = WebSocket("/ws", namespaces=[channel])
    app = _app(Router(), endpoint)
    with _client(app) as client:
        with client.websocket_connect("/ws") as socket:
            for project_id in (7, 8):
                reply = _call(socket, project_id, "rename", project_id=project_id)
                assert reply["result"] == [f"ada/{project_id}"] * 2
            for project_id in (9, 10):
                assert "result" in _call(
                    socket, project_id, "changes.open", project_id=project_id
                )
                event = socket.receive_json()
                assert event["params"]["payload"] == f"ada/{project_id}"
                assert socket.receive_json()["params"].keys() >= {"streamId"}
            for method in ("rename", "changes.open"):
                reply = _call(socket, 11, method, project_id=0)
                assert reply["error"]["data"]["problem"]["code"] == "project_missing"
        projects = client.portal.call(app.state.dishka_container.get, Projects)
        assert projects.opened == [7, 8, 9, 10]


def test_session_services_build_on_the_project_of_every_transport() -> None:
    lifecycle: list[str] = []

    @dataclass(frozen=True, slots=True)
    class Feed:
        name: str

    class Feeds(Provider):
        project = from_context(Project, scope=Scope.SESSION)

        @provide(scope=Scope.SESSION)
        async def feed(self, project: Project) -> AsyncIterator[Feed]:
            lifecycle.append(f"open {project.id}")
            yield Feed(f"feed-{project.id}")
            lifecycle.append(f"close {project.id}")

    router = Router(prefix="/projects/{project_id}", requires=accessible_project)

    @router.get("/feed")
    async def read(feed: Inject[Feed], project: Inject[Project]) -> str:
        return f"{feed.name} {project.id}"

    channel = WebSocketNamespace()

    @channel.method()
    async def current(feed: Inject[Feed]) -> str:
        return feed.name

    endpoint = WebSocket("/live", namespaces=[channel])
    router.include_websocket(endpoint)
    app = _app(router, providers=[Services, Feeds])
    with _client(app) as client:
        assert client.get("/projects/3/feed").json() == "feed-3 3"
        with client.websocket_connect("/projects/7/live") as socket:
            for index in (1, 2):
                assert _call(socket, index, "current")["result"] == "feed-7"
            assert lifecycle == ["open 3", "close 3", "open 7"]
    assert lifecycle[-1] == "close 7"


def test_a_gate_can_use_a_session_service_built_on_an_earlier_value() -> None:
    @dataclass(frozen=True, slots=True)
    class Quota:
        project: Project

    class Quotas(Provider):
        project = from_context(Project, scope=Scope.SESSION)
        quota = provide(Quota, scope=Scope.SESSION)

    @gate(requires=accessible_project)
    def within_quota(quota: Inject[Quota]) -> bool:
        return quota.project.id == 7

    router = Router(prefix="/projects/{project_id}", requires=within_quota)

    @router.socket("/live")
    async def live(socket: Inject[Socket], project: Inject[Project]) -> None:
        await socket.send(project.owner)

    with (
        _client(_app(router, providers=[Services, Quotas])) as client,
        client.websocket_connect("/projects/7/live") as socket,
    ):
        assert socket.receive_text() == "ada"


def test_startup_reports_operations_without_the_gate() -> None:
    router = Router()
    router.get("/projects/{project_id}", requires=accessible_project)(lambda: True)

    @router.get("/latest")
    async def latest(project: Inject[Project]) -> int:
        return project.id

    channel = WebSocketNamespace()

    @channel.method()
    async def current(project: Inject[Project]) -> int:
        return project.id

    socket = WebSocket("/ws", namespaces=[channel])
    report = _composition(router, socket).check(FastAPI())
    assert [(issue.code, issue.locations[0]) for issue in report.issues] == [
        ("canon.providers.E002", "WEBSOCKET /ws (current)"),
        ("canon.providers.E003", "GET /latest"),
    ]


@pytest.mark.parametrize("transport", ["http", "websocket"])
def test_two_gates_cannot_supply_one_type_to_an_operation(transport: str) -> None:
    router = Router(prefix="/projects/{project_id}", requires=accessible_project)
    if transport == "http":
        router.get("/settings", requires=other_project)(lambda: True)
        operation = "/projects/{project_id}/settings"
    else:
        channel = WebSocketNamespace()

        @channel.method(requires=other_project)
        async def current() -> bool:
            return True

        socket = WebSocket("/live", namespaces=[channel])
        router.include_websocket(socket)
        operation = "/projects/{project_id}/live (current)"
    [issue] = _composition(router).check(FastAPI()).issues
    assert "'accessible_project' and 'other_project'" in issue.message
    assert f"supply Project to {operation}" in issue.message


def test_one_requirement_cannot_combine_two_sources_of_a_type() -> None:
    with pytest.raises(ConfigurationError, match="both supply Project"):
        Router(
            prefix="/projects/{project_id}",
            requires=[accessible_project, other_project],
        )


@pytest.mark.parametrize(
    ("scope", "requires", "message"),
    [
        (Scope.REQUEST, (), "Remove the provider"),
        (Scope.SESSION, small, "supplies it for each call"),
    ],
)
def test_a_provider_cannot_hide_the_value_of_a_gate(
    scope: Scope, requires: Gate | tuple[Gate, ...], message: str
) -> None:
    bindings = Provider()
    bindings.from_context(Project, scope=scope)
    channel = WebSocketNamespace()

    @channel.method(requires=requires)
    async def current(project_id: int) -> int:
        return project_id

    socket = WebSocket(
        "/projects/{project_id}", namespaces=[channel], requires=accessible_project
    )
    composition = Composition(
        features=[
            Feature(name="projects", sockets=[socket], providers=[Services, bindings])
        ]
    )
    [issue] = composition.check(FastAPI()).issues
    assert "Project" in issue.message
    assert message in issue.message


def test_a_wrong_value_never_reaches_a_route() -> None:
    router = Router()

    @router.get("/project", requires=broken)
    async def read(project: Inject[Project]) -> str:
        pytest.fail("The handler ran without a project")

    with (
        _client(_app(router, providers=())) as client,
        pytest.raises(ConfigurationError, match="Project"),
    ):
        client.get("/project")


def test_a_wrong_value_never_reaches_a_method() -> None:
    channel = WebSocketNamespace()

    @channel.method(requires=broken)
    async def read(project: Inject[Project]) -> str:
        pytest.fail("The handler ran without a project")

    endpoint = WebSocket("/ws", namespaces=[channel])
    with (
        _client(_app(Router(), endpoint, providers=())) as client,
        client.websocket_connect("/ws") as socket,
    ):
        assert _call(socket, 1, "read")["error"]["code"] == -32603


def _call(socket: Any, request_id: int, method: str, **params: object) -> Any:
    request = {"jsonrpc": "2.0", "id": request_id, "method": method}
    socket.send_json(request | ({"params": params} if params else {}))
    reply = socket.receive_json()
    assert reply["id"] == request_id
    return reply


def _composition(
    router: Router, *sockets: WebSocket, providers: Any = (Services,)
) -> Composition:
    return Composition(
        features=[
            Feature(
                name="projects", routers=[router], sockets=sockets, providers=providers
            )
        ]
    )


def _app(router: Router, *sockets: WebSocket, providers: Any = (Services,)) -> FastAPI:
    return _composition(router, *sockets, providers=providers).build(FastAPI())


def _client(app: FastAPI) -> Any:
    return TestClient(app, cookies={"access": "ada"})
