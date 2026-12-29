import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope, provide
from fastapi import Depends, FastAPI, Header
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection
from starlette.testclient import WebSocketDenialResponse
from starlette.types import ASGIApp, Message, Receive, Scope as ASGIScope, Send

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Gate,
    Inject,
    Router,
    WebSocket,
    authenticated,
    gate,
    public,
)
from fastapi_canon.websockets import Socket


@dataclass
class Resource:
    closed: bool = False


@dataclass(frozen=True)
class User:
    name: str


@dataclass(frozen=True)
class Access:
    project_id: int


@dataclass(frozen=True)
class Session:
    access: Access


class Denied(Exception):
    pass


DENIED = Error(error=Denied, status=403, code="denied")


class ObservedAccepts:
    def __init__(self, app: ASGIApp, events: list[str]) -> None:
        self.app = app
        self.events = events

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        async def observe(message: Message) -> None:
            if message["type"] == "websocket.accept":
                self.events.append("accept")
            await send(message)

        await self.app(scope, receive, observe)


@pytest.mark.parametrize("kind", ["websocket", "stream", "socket"])
def test_admission_runs_in_order_and_closes_resources_before_accepting(  # noqa: C901 -- one scenario with shared setup
    kind: str,
) -> None:
    events: list[str] = []
    resources: list[Resource] = []

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            resource = Resource()
            resources.append(resource)
            events.append("open")
            try:
                yield resource
            finally:
                resource.closed = True
                events.append("close")

    @authenticated(denied=Error(error=Denied, status=401, code="sign_in"))
    async def signed_in(connection: HTTPConnection) -> User:
        events.append("authenticate")
        return User(connection.headers["x-token"])

    @gate(requires=signed_in)
    def allowed(user: Inject[User]) -> bool:
        events.append("gate")
        return user.name == "allowed"

    async def audit() -> None:
        events.append("dependency")

    async def authorize(
        project_id: int,
        resource: Inject[Resource],
        token: Annotated[str, Header(alias="X-Token")],
    ) -> Access:
        assert not resource.closed
        assert token == "allowed"
        events.append("authorize")
        return Access(project_id)

    @gate()
    async def open_session(
        first: Annotated[Access, Depends(authorize)],
        second: Annotated[Access, Depends(authorize)],
        resource: Inject[Resource],
    ) -> Session:
        assert first is second
        assert resource is resources[-1]
        events.append("session")
        return Session(first)

    path = "/projects/{project_id}"
    requires = [allowed, open_session]
    endpoint = WebSocket(path, requires=requires) if kind == "websocket" else None
    router = Router(
        namespace="projects", dependencies=[Depends(audit)], websocket=endpoint
    )
    if kind == "websocket":

        @router.ws.method(requires=public)
        async def identifier(session: Inject[Session]) -> int:
            assert resources[-1].closed
            return session.access.project_id

    elif kind == "stream":

        @router.stream(path, requires=requires)
        async def frames(session: Inject[Session]) -> AsyncIterator[bytes]:
            assert resources[-1].closed
            yield str(session.access.project_id).encode()

    else:

        @router.socket(path, requires=requires)
        async def handler(socket: Inject[Socket], session: Inject[Session]) -> None:
            assert resources[-1].closed
            await socket.send(str(session.access.project_id))

    feature = Feature(name="projects", routers=[router], providers=[Resources()])
    app = Composition(features=[feature]).build(FastAPI())

    with TestClient(ObservedAccepts(app, events)) as client:
        for project_id in (7, 8):
            with client.websocket_connect(
                f"/projects/{project_id}", headers={"X-Token": "allowed"}
            ) as socket:
                if kind == "websocket":
                    socket.send_json(
                        {"jsonrpc": "2.0", "id": 1, "method": "projects.identifier"}
                    )
                    received = socket.receive_json()["result"]
                elif kind == "stream":
                    received = int(socket.receive_bytes())
                else:
                    received = int(socket.receive_text())
                assert received == project_id
    assert len(resources) == 2
    assert resources[0] is not resources[1]
    assert (
        events
        == [
            "dependency",
            "authenticate",
            "gate",
            "open",
            "authorize",
            "session",
            "close",
            "accept",
        ]
        * 2
    )


def test_router_gates_refuse_before_router_dependencies_run() -> None:
    events: list[str] = []

    @authenticated(denied=Error(error=Denied, status=401, code="sign_in"))
    async def signed_in(connection: HTTPConnection) -> User:
        if "x-token" not in connection.headers:
            raise Denied
        return User(connection.headers["x-token"])

    async def slot() -> AsyncIterator[None]:
        events.append("take")
        yield
        events.append("release")

    router = Router(requires=signed_in, dependencies=[Depends(slot)])

    @router.socket("/live")
    async def live(socket: Inject[Socket]) -> None:
        events.append("handler")

    feature = Feature(name="live", routers=[router])
    app = Composition(features=[feature]).build(FastAPI())
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as denied,
            client.websocket_connect("/live"),
        ):
            pytest.fail("The handshake was accepted")
        assert denied.value.status_code == 401
        assert events == []
        with client.websocket_connect("/live", headers={"X-Token": "ada"}) as socket:
            assert socket.receive()["code"] == 1000
    assert events == ["take", "handler", "release"]


def failing_preparation_app(failure: str, events: list[str]) -> FastAPI:
    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            events.append("open")
            try:
                yield Resource()
            finally:
                events.append("close")
                if failure == "cleanup":
                    raise Denied("cleanup failed")

    async def authorize(resource: Inject[Resource]) -> Access:
        if failure == "dependency":
            raise Denied("access denied")
        return Access(7)

    @gate()
    async def open_session(access: Annotated[Access, Depends(authorize)]) -> Session:
        if failure == "gate":
            raise Denied("gate failed")
        return Session(access)

    return prepared_app(open_session, Resources(), events)


def prepared_app(open_session: Gate, provider: Provider, events: list[str]) -> FastAPI:
    router = Router(raises=[DENIED])

    @router.socket("/projects", requires=open_session)
    async def handler(socket: Inject[Socket], session: Inject[Session]) -> None:
        events.append("handler")

    feature = Feature(name="projects", routers=[router], providers=[provider])
    return Composition(features=[feature]).build(FastAPI())


@pytest.mark.parametrize("failure", ["dependency", "gate"])
def test_failed_preparation_cleans_up_before_refusing(failure: str) -> None:
    events: list[str] = []
    app = failing_preparation_app(failure, events)
    with (
        TestClient(ObservedAccepts(app, events)) as client,
        pytest.raises(WebSocketDenialResponse) as denied,
        client.websocket_connect("/projects"),
    ):
        pytest.fail("Failed preparation must not accept a connection")
    assert (denied.value.status_code, denied.value.json()["code"]) == (403, "denied")
    assert events == ["open", "close"]


def test_failed_cleanup_rejects_the_connection() -> None:
    events: list[str] = []
    app = failing_preparation_app("cleanup", events)
    with (
        TestClient(ObservedAccepts(app, events)) as client,
        pytest.raises(ExceptionGroup, match="Cleanup context errors"),
        client.websocket_connect("/projects"),
    ):
        pytest.fail("Failed cleanup must not accept a connection")
    assert events == ["open", "close"]


async def test_cancelled_preparation_releases_request_resources() -> None:
    entered = asyncio.Event()
    events: list[str] = []

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def resource(self) -> AsyncIterator[Resource]:
            events.append("open")
            try:
                yield Resource()
            finally:
                events.append("close")

    @gate()
    async def open_session(resource: Inject[Resource]) -> Session:
        entered.set()
        await asyncio.Future[None]()
        return Session(Access(7))

    app = prepared_app(open_session, Resources(), events)
    received: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        received.append(message)

    async with asyncio.timeout(5), app.router.lifespan_context(app):
        task = asyncio.create_task(
            app(
                {
                    "type": "websocket",
                    "path": "/projects",
                    "headers": [],
                    "query_string": b"",
                    "scheme": "ws",
                },
                receive,
                send,
            )
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert events == ["open", "close"]
    assert received == []
