import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from threading import Event
from typing import Annotated, Any
from uuid import UUID

import pytest
from dishka import Provider, Scope, provide
from fastapi import Depends, FastAPI, Header, HTTPException, WebSocketDisconnect
from fastapi import WebSocket as FastAPIWebSocket
from fastapi.testclient import TestClient
from fastapi_canon import Composition, Error, Feature, Inject, Router, WebSocket
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    Connection,
    ConnectionClose,
    Socket,
)
from fastapi_canon.websockets.adapters.serving import FastApiSocket
from fastapi_canon.websockets.connection import Disconnect
from pydantic import BaseModel
from starlette.testclient import WebSocketDenialResponse
from tests.fixtures.lifetimes import cancelling
from tests.fixtures.websockets import app_with, drain_of

KNOWN_JOB = UUID(int=1)
UNKNOWN_JOB = UUID(int=2)


class EchoParams(BaseModel):
    value: str


class JobNotFound(Exception):
    pass


class SignInRequired(Exception):
    pass


JOB_NOT_FOUND = Error(error=JobNotFound, status=404, code="job_not_found")


@dataclass(frozen=True)
class Actor:
    name: str


@dataclass(frozen=True)
class JobOutput:
    frames: tuple[bytes, ...]


@dataclass(frozen=True)
class JobSession:
    job_id: UUID
    actor: Actor


async def get_actor() -> Actor:
    return Actor("ada")


async def open_job_session(
    job_id: UUID, actor: Annotated[Actor, Depends(get_actor)]
) -> JobSession:
    if job_id != KNOWN_JOB:
        raise JobNotFound("Private job details")
    return JobSession(job_id, actor)


def echo_app(
    *, connections: list[Connection] | None = None, dependency: Any = None
) -> FastAPI:
    channel = WebSocket("/rpc/{endpoint}", default_namespace="demo")

    @channel.method()
    async def echo(params: EchoParams, connection: Inject[Connection]) -> EchoParams:
        if connections is not None:
            connections.append(connection)
        return params

    router = Router(
        prefix="/api",
        dependencies=() if dependency is None else (Depends(dependency),),
    )
    router.include_websocket(channel)
    return app_with(router)


def job_app(
    *, raises: Sequence[Error] = (JOB_NOT_FOUND,), released: list[bool] | None = None
) -> FastAPI:
    router = Router(prefix="/jobs/{job_id}", raises=raises)
    events = WebSocket("/events", default_namespace="jobs", context=open_job_session)

    @events.method()
    async def describe(session: Inject[JobSession]) -> str:
        return f"{session.actor.name}:{session.job_id}"

    router.include_websocket(events)

    @router.stream("/output", context=open_job_session)
    async def output(
        session: Inject[JobSession], source: Inject[JobOutput]
    ) -> AsyncIterator[bytes]:
        try:
            for frame in source.frames:
                yield frame
            await asyncio.Event().wait()
        finally:
            if released is not None:
                released.append(True)

    @router.stream("/broken", context=open_job_session)
    async def broken(session: Inject[JobSession]) -> AsyncIterator[bytes]:
        yield b"first"
        raise JobNotFound("Private job details")

    @router.socket("/terminal", context=open_job_session)
    async def terminal(socket: Inject[Socket], session: Inject[JobSession]) -> None:
        try:
            await socket.send(f"hello {session.actor.name}")
            async for message in socket:
                if message == "delete":
                    raise JobNotFound("Private job details")
                await socket.send(message)
        finally:
            if released is not None:
                released.append(True)

    return app_with(router, services=[JobOutput((b"one", b"two"))])


def denied_handshake(app: FastAPI, path: str) -> WebSocketDenialResponse:
    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDenialResponse) as denied,
        client.websocket_connect(path),
    ):
        pytest.fail("The handshake was accepted")
    return denied.value


def echo_request(value: str, *, identifier: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": identifier,
        "method": "demo.echo",
        "params": {"value": value},
    }


@dataclass
class RawConnection:
    path: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    incoming: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    accepted: asyncio.Event = field(default_factory=asyncio.Event)

    async def run(self, app: FastAPI) -> None:
        self.incoming.put_nowait({"type": "websocket.connect"})
        scope = {
            "type": "websocket",
            "path": self.path,
            "query_string": b"",
            "headers": [],
        }
        await app(scope, self.incoming.get, self._send)

    async def _send(self, message: Any) -> None:
        self.messages.append(message)
        if message["type"] == "websocket.accept":
            self.accepted.set()


def test_router_serves_websocket_with_fastapi_options() -> None:
    dependencies_called = []
    handshakes: list[Connection] = []

    async def dependency() -> None:
        dependencies_called.append(True)

    app = echo_app(connections=handshakes, dependency=dependency)
    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/api/rpc/primary?endpoint=ignored&view=compact",
            headers={"x-test": "yes"},
            subprotocols=["rpc.test"],
        ) as websocket,
    ):
        websocket.send_json(echo_request("hello"))
        assert websocket.receive_json() == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"value": "hello"},
        }

    assert dependencies_called == [True]
    assert len(handshakes) == 1
    connection = handshakes[0]
    assert connection.path == "/api/rpc/primary"
    assert connection.path_params == {"endpoint": "primary"}
    assert connection.query_params == {"endpoint": "ignored", "view": "compact"}
    assert connection.headers["x-test"] == "yes"
    assert connection.subprotocols == ("rpc.test",)
    assert connection.client is not None


def test_repeated_test_client_disconnects_do_not_leak_cancellation() -> None:
    with TestClient(echo_app()) as client:
        for value in range(200):
            with client.websocket_connect("/api/rpc/primary") as websocket:
                websocket.send_json(echo_request(str(value), identifier=value))
                assert websocket.receive_json()["result"] == {"value": str(value)}


def test_router_serves_bidirectional_streams_without_cancellation_leaks() -> None:
    router = Router()

    @router.stream("/voice/{session_id}/media")
    async def media(
        session_id: int,
        frames: Inject[BinaryInput],
        output: Inject[BinaryOutput],
    ) -> None:
        async for frame in frames:
            await output.send(str(session_id).encode() + b":" + frame)

    with TestClient(app_with(router)) as client:
        for session_id in range(200):
            with client.websocket_connect(f"/voice/{session_id}/media") as websocket:
                websocket.send_bytes(b"pcm")
                assert websocket.receive_bytes() == f"{session_id}:pcm".encode()
                websocket.send_text('{"type":"end"}')
                assert websocket.receive()["code"] == 1000


def test_router_rejects_invalid_stream_path_variables_as_not_found() -> None:
    router = Router()

    @router.stream("/voice/{session_id}/media")
    async def media(session_id: int, output: Inject[BinaryOutput]) -> None: ...

    denied = denied_handshake(app_with(router), "/voice/abc/media")
    assert denied.status_code == 404


async def test_send_translates_websocket_disconnect() -> None:
    socket = await _socket_failing_with(WebSocketDisconnect())

    with pytest.raises(Disconnect):
        await socket.send("message")


async def test_send_preserves_unexpected_runtime_errors() -> None:
    socket = await _socket_failing_with(RuntimeError("invalid WebSocket state"))

    with pytest.raises(RuntimeError, match="invalid WebSocket state"):
        await socket.send("message")


CHALLENGE = {"WWW-Authenticate": "Bearer"}


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (SignInRequired(), "sign_in_required"),
        (HTTPException(401, "Sign in", headers=CHALLENGE), "http_401"),
    ],
)
def test_context_denies_the_handshake_with_status_and_headers(
    failure: Exception, code: str
) -> None:
    async def authenticate(
        authorization: Annotated[str | None, Header()] = None,
    ) -> Actor:
        if authorization == "Bearer secret":
            return Actor("ada")
        raise failure

    sign_in_required = Error(
        error=SignInRequired, status=401, code="sign_in_required", headers=CHALLENGE
    )
    router = Router()

    @router.stream("/frames", context=authenticate, raises=[sign_in_required])
    async def frames(actor: Inject[Actor]) -> AsyncIterator[bytes]:
        yield actor.name.encode()

    app = app_with(router)
    denied = denied_handshake(app, "/frames")
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"] == "Bearer"
    assert denied.headers["content-type"] == "application/problem+json"
    assert denied.json()["code"] == code
    with (
        TestClient(app) as client,
        client.websocket_connect(
            "/frames", headers={"authorization": "Bearer secret"}
        ) as websocket,
    ):
        assert websocket.receive_bytes() == b"ada"


def socket_app() -> FastAPI:
    router = Router()
    router.include_websocket(WebSocket("/rpc"))
    return app_with(router)


async def run_after_cancellations(
    connection: RawConnection, app: FastAPI, cancellations: int
) -> None:
    task = asyncio.current_task()
    assert task is not None
    for _ in range(cancellations):
        task.cancel("previous cancellation")
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(0)
    await connection.run(app)


@pytest.mark.parametrize("previous_cancellations", [0, 1])
async def test_serving_propagates_server_cancellation(
    previous_cancellations: int,
) -> None:
    app = socket_app()
    connection = RawConnection("/rpc")
    async with asyncio.timeout(10), app.router.lifespan_context(app):
        drain = await drain_of(app)
        serving = asyncio.create_task(
            run_after_cancellations(connection, app, previous_cancellations)
        )
        await connection.accepted.wait()
        serving.cancel("server cancellation")
        with pytest.raises(asyncio.CancelledError, match="server cancellation"):
            await serving

    assert serving.cancelling() == previous_cancellations + 1
    assert [message["type"] for message in connection.messages] == [
        "websocket.accept",
        "websocket.close",
    ]
    assert drain.connection_count == 0


@pytest.mark.parametrize("previous_cancellations", [0, 1])
async def test_draining_ends_serving_without_cancelling_the_caller(
    previous_cancellations: int,
) -> None:
    app = socket_app()
    connection = RawConnection("/rpc")
    async with asyncio.timeout(10), app.router.lifespan_context(app):
        drain = await drain_of(app)
        serving = asyncio.create_task(
            run_after_cancellations(connection, app, previous_cancellations)
        )
        await connection.accepted.wait()
        await drain.drain(timeout_seconds=0)
        await serving

    assert serving.cancelling() == previous_cancellations
    assert [message["type"] for message in connection.messages] == [
        "websocket.accept",
        "websocket.close",
    ]
    assert drain.connection_count == 0


def test_import_without_required_fastapi_reports_broken_install() -> None:
    code = """
import importlib.abc
import sys

class BlockFastApi(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "fastapi" or fullname.startswith("fastapi."):
            raise ModuleNotFoundError("blocked fastapi", name=fullname)
        return None

sys.meta_path.insert(0, BlockFastApi())
try:
    import fastapi_canon.websockets.adapters
except ModuleNotFoundError as error:
    print(error.name, error, sep="|")
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert result.stdout.strip() == "fastapi|blocked fastapi"


def test_context_reaches_json_rpc_handlers() -> None:
    with (
        TestClient(job_app()) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}/events") as websocket,
    ):
        websocket.send_json({"jsonrpc": "2.0", "id": 1, "method": "jobs.describe"})
        assert websocket.receive_json()["result"] == f"ada:{KNOWN_JOB}"


def test_binary_streams_receive_the_context_and_are_released_on_disconnect() -> None:
    released: list[bool] = []

    with (
        TestClient(job_app(released=released)) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}/output") as websocket,
    ):
        assert websocket.receive_bytes() == b"one"
        assert websocket.receive_bytes() == b"two"
    assert released == [True]


@pytest.mark.parametrize("path", ["events", "output", "terminal"])
def test_context_failures_deny_the_handshake_with_problem_details(path: str) -> None:
    released: list[bool] = []

    denied = denied_handshake(job_app(released=released), f"/jobs/{UNKNOWN_JOB}/{path}")

    assert denied.status_code == 404
    assert denied.json()["code"] == "job_not_found"
    assert "Private" not in denied.text
    assert released == []


def test_undeclared_context_failures_propagate() -> None:
    with (
        TestClient(job_app(raises=())) as client,
        pytest.raises(JobNotFound),
        client.websocket_connect(f"/jobs/{UNKNOWN_JOB}/events"),
    ):
        pytest.fail("The handshake was accepted")


def test_accepted_streams_close_with_the_declared_error() -> None:
    with (
        TestClient(job_app()) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}/broken") as websocket,
    ):
        assert websocket.receive_bytes() == b"first"
        assert websocket.receive() == {
            "type": "websocket.close",
            "code": 1008,
            "reason": "job_not_found",
        }


def test_context_values_are_injected_by_the_annotated_type() -> None:
    class GuestJobSession(JobSession):
        pass

    async def open_guest_session(job_id: UUID) -> JobSession:
        return GuestJobSession(job_id, Actor("guest"))

    router = Router()

    @router.stream("/jobs/{job_id}", context=open_guest_session)
    async def frames(session: Inject[JobSession]) -> AsyncIterator[bytes]:
        yield session.actor.name.encode()

    with (
        TestClient(app_with(router)) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}") as websocket,
    ):
        assert websocket.receive_bytes() == b"guest"


def test_context_runs_when_the_handler_does_not_inject_it() -> None:
    called: list[bool] = []
    router = Router(raises=[JOB_NOT_FOUND])

    @router.socket("/jobs/{job_id}", context=open_job_session)
    async def handler(socket: Inject[Socket]) -> None:
        called.append(True)
        await socket.close()

    app = app_with(router)
    assert denied_handshake(app, f"/jobs/{UNKNOWN_JOB}").status_code == 404
    assert called == []
    with (
        TestClient(app) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}") as websocket,
    ):
        assert websocket.receive()["code"] == 1000
    assert called == [True]


async def untyped_context(job_id: UUID):
    return Actor("ada")


async def any_context(job_id: UUID) -> Any:
    return Actor("ada")


async def object_context(job_id: UUID) -> object:
    return Actor("ada")


async def empty_context(job_id: UUID) -> None:
    return None


async def generator_context(job_id: UUID) -> AsyncIterator[Actor]:
    yield Actor("ada")


@pytest.mark.parametrize(
    "context",
    [untyped_context, any_context, object_context, empty_context, generator_context],
)
@pytest.mark.parametrize("kind", ["rpc", "stream"])
def test_context_functions_need_a_concrete_return_class(
    kind: str, context: Callable[..., Awaitable[Any]]
) -> None:
    router = Router()

    async def frames() -> AsyncIterator[bytes]:
        yield b""

    with pytest.raises(ConfigurationError, match="needs a concrete class") as failure:
        if kind == "rpc":
            router.include_websocket(WebSocket("/jobs/{job_id}", context=context))
        else:
            router.stream("/jobs/{job_id}", context=context)(frames)
    assert context.__name__ in str(failure.value)
    assert router.routes == []


def test_context_expects_a_function() -> None:
    router = Router()
    channel = WebSocket("/jobs/{job_id}", context=JobSession)  # type: ignore[arg-type]  # Invalid argument under test.

    with pytest.raises(ConfigurationError, match="context= expects a function"):
        router.include_websocket(channel)


@pytest.mark.parametrize("stage", ["dependency", "provider", "context"])
def test_failures_before_acceptance_release_request_resources(stage: str) -> None:
    calls: list[str] = []

    class Resources(Provider):
        @provide(scope=Scope.REQUEST)
        async def actor(self) -> AsyncIterator[Actor]:
            calls.append("enter")
            try:
                if stage == "provider":
                    raise JobNotFound
                yield Actor("ada")
            finally:
                calls.append("exit")

    async def authorize() -> None:
        calls.append("dependency")
        if stage == "dependency":
            raise JobNotFound

    async def context(job_id: UUID, actor: Inject[Actor]) -> JobSession:
        calls.append("context")
        raise JobNotFound

    router = Router(raises=[JOB_NOT_FOUND])

    @router.socket("/jobs/{job_id}", context=context, dependencies=[Depends(authorize)])
    async def handler(socket: Inject[Socket]) -> None:
        calls.append("handler")

    feature = Feature(name="jobs", routers=[router], providers=[Resources()])
    app = Composition(features=[feature]).build(FastAPI())

    denied = denied_handshake(app, f"/jobs/{KNOWN_JOB}")

    assert (denied.status_code, denied.json()["code"]) == (404, "job_not_found")
    assert (
        calls
        == {
            "dependency": ["dependency"],
            "provider": ["dependency", "enter", "exit"],
            "context": ["dependency", "enter", "context", "exit"],
        }[stage]
    )


@pytest.mark.parametrize("closed_by", ["handler", "client"])
async def test_declared_failures_do_not_close_a_closed_socket_again(
    closed_by: str,
) -> None:
    router = Router(raises=[JOB_NOT_FOUND])

    @router.socket("/terminal")
    async def terminal(socket: Inject[Socket]) -> None:
        if closed_by == "handler":
            await socket.close(ConnectionClose.TRY_AGAIN_LATER, reason="done")
        else:
            async for _ in socket:
                pytest.fail("The client sent no message")
        raise JobNotFound

    app = app_with(router)
    connection = RawConnection("/terminal")
    async with asyncio.timeout(10), app.router.lifespan_context(app):
        serving = asyncio.create_task(connection.run(app))
        await connection.accepted.wait()
        if closed_by == "client":
            connection.incoming.put_nowait(
                {"type": "websocket.disconnect", "code": 1000}
            )
        await serving

    closes = [
        message["reason"] for message in connection.messages if "reason" in message
    ]
    assert closes == (["done"] if closed_by == "handler" else [])


class SessionResource:
    pass


class SessionResources(Provider):
    def __init__(self, calls: list[str], released: Event) -> None:
        super().__init__()
        self.calls = calls
        self.released = released

    @provide(scope=Scope.SESSION)
    async def resource(self) -> AsyncIterator[SessionResource]:
        self.calls.append("enter")
        try:
            yield SessionResource()
        finally:
            self.calls.append("exit")
            self.released.set()


def test_disconnects_cancel_pending_work_before_releasing_the_session() -> None:
    calls: list[str] = []
    released = Event()
    router = Router()

    @router.socket("/jobs")
    async def handler(
        socket: Inject[Socket], resource: Inject[SessionResource]
    ) -> None:
        acquiring = asyncio.Event()

        async def acquire() -> None:
            calls.append("acquire")
            acquiring.set()
            try:
                await asyncio.Event().wait()
            finally:
                calls.append("cancelled")

        async with cancelling(asyncio.create_task(acquire())):
            await acquiring.wait()
            await socket.send("pending")
            async for _ in socket:
                pytest.fail("The client sent no message")

    providers = [SessionResources(calls, released)]
    feature = Feature(name="jobs", routers=[router], providers=providers)
    app = Composition(features=[feature]).build(FastAPI())
    with TestClient(app) as client:
        with client.websocket_connect("/jobs") as websocket:
            assert websocket.receive_text() == "pending"
        assert released.wait(timeout=5)
        assert calls == ["enter", "acquire", "cancelled", "exit"]


async def test_cancellation_releases_the_handler_before_the_session() -> None:
    calls: list[str] = []
    started = asyncio.Event()
    router = Router()

    @router.socket("/jobs")
    async def handler(
        socket: Inject[Socket], resource: Inject[SessionResource]
    ) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            calls.append("handler cleanup")

    providers = [SessionResources(calls, Event())]
    feature = Feature(name="jobs", routers=[router], providers=providers)
    app = Composition(features=[feature]).build(FastAPI())
    async with asyncio.timeout(10), app.router.lifespan_context(app):
        serving = asyncio.create_task(RawConnection("/jobs").run(app))
        async with cancelling(serving):
            await started.wait()
        with pytest.raises(asyncio.CancelledError):
            await serving
    assert calls == ["enter", "handler cleanup", "exit"]


def test_sockets_exchange_mixed_messages_until_a_declared_error_closes_them() -> None:
    released: list[bool] = []

    with (
        TestClient(job_app(released=released)) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}/terminal") as websocket,
    ):
        assert websocket.receive_text() == "hello ada"
        websocket.send_bytes(b"\x00\xff")
        assert websocket.receive_bytes() == b"\x00\xff"
        websocket.send_text('{"id":1}')
        assert websocket.receive_text() == '{"id":1}'
        websocket.send_text("delete")
        with pytest.raises(WebSocketDisconnect) as closed:
            websocket.receive_text()
    assert (closed.value.code, closed.value.reason) == (1008, "job_not_found")
    assert released == [True]


def test_socket_disconnects_release_the_handler() -> None:
    released: list[bool] = []

    with (
        TestClient(job_app(released=released)) as client,
        client.websocket_connect(f"/jobs/{KNOWN_JOB}/terminal") as websocket,
    ):
        assert websocket.receive_text() == "hello ada"
    assert released == [True]


async def _socket_failing_with(error: Exception) -> FastApiSocket:
    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: Any) -> None:
        if message["type"] == "websocket.send":
            raise error

    scope = {"type": "websocket", "path": "/", "query_string": b"", "headers": []}
    websocket = FastAPIWebSocket(scope, receive, send)
    await websocket.accept()
    return FastApiSocket(websocket)
