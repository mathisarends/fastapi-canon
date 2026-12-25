import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

import pytest
from fastapi_canon import Error, Router
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.definition import ServiceDefinition

from tests.fixtures.contracts import contract_of
from tests.fixtures.lifetimes import cancelling, closed_after
from tests.fixtures.websocket_calls import group_of, server_for
from tests.fixtures.websockets import CamelModel, app_for
from tests.unit.websockets.deadlines import ControlledDeadlines
from tests.unit.websockets.tasks import serve, served
from tests.unit.websockets.testing import (
    CallFailed,
    InMemorySocket,
    WebSocketTestClient,
)


@pytest.mark.parametrize("interrupt", ["timeout", "cancel"])
async def test_subscription_ack_is_not_followed_by_a_second_response(
    monkeypatch, interrupt
):
    from fastapi_canon.websockets.dependencies import EmptyResolver
    from fastapi_canon.websockets.envelopes import RequestEnvelope
    from fastapi_canon.websockets.server import (
        CLIENT_CANCEL,
    )
    from fastapi_canon.websockets.subscriptions import SubscriptionSession

    clock = ControlledDeadlines(monkeypatch)
    exiting, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    responses = []
    router = Router(namespace="session")

    class BlockingCleanup(Middleware):
        @asynccontextmanager
        async def request(self, scope):
            yield
            exiting.set()
            await asyncio.Future()

    @router.ws.stream()
    async def events() -> AsyncIterator[int]:
        started.set()
        await release.wait()
        yield 42

    async def send(message):
        responses.append(json.loads(message))

    session = SubscriptionSession(
        group_of(router).protocol.subscriptions,
        EmptyResolver(),
        send,
        limit=1,
        server=server_for(
            router,
            limits=Limits(request_timeout_seconds=5),
            middleware=[BlockingCleanup()],
        ),
    )
    task = asyncio.create_task(
        session.handle(
            RequestEnvelope(jsonrpc="2.0", id=1, method="session.events.open")
        )
    )
    async with asyncio.timeout(2), closed_after(session), cancelling(task):
        _, deadline = await clock.next()
        await exiting.wait()
        await started.wait()
        assert responses == [{"jsonrpc": "2.0", "id": 1, "result": {"streamId": "1"}}]
        if interrupt == "timeout":
            clock.expire(deadline)
        else:
            task.cancel(CLIENT_CANCEL)
        assert await task is None
        release.set()
        await session.wait_finished()
        assert responses[1]["params"]["payload"] == 42
        assert responses[2]["params"]["complete"] is True


async def test_deadline_bounds_subscription_handshake_but_does_not_limit_stream(
    monkeypatch,
):
    clock = ControlledDeadlines(monkeypatch)
    entered = asyncio.Event()
    stream_started = asyncio.Event()
    release_stream = asyncio.Event()
    stream_stopped = asyncio.Event()
    router = Router(namespace="session")

    @router.ws.method(timeout_seconds=None)
    async def occupy() -> None:
        entered.set()
        await asyncio.Future()

    @router.ws.stream()
    async def events() -> AsyncIterator[str]:
        stream_started.set()
        try:
            await release_stream.wait()
            yield "after handshake"
        finally:
            stream_stopped.set()

    service = ServiceDefinition(
        limits=Limits(max_concurrency=1, request_timeout_seconds=5)
    )
    service.socket("/ws", groups=[group_of(router)])
    socket = InMemorySocket("/ws")
    async with asyncio.timeout(2), served(service, socket):
        await socket.client_send(
            json.dumps({"jsonrpc": "2.0", "method": "session.occupy", "id": 1})
        )
        await entered.wait()
        await socket.client_send(
            json.dumps({"jsonrpc": "2.0", "method": "session.events.open", "id": 2})
        )
        _, handshake_timeout = await clock.next()
        clock.expire(handshake_timeout)
        response = json.loads(await socket.client_receive())
        assert response["id"] == 2
        assert response["error"]["data"]["code"] == "request_timeout"
        assert not stream_started.is_set()
        await socket.client_send(
            json.dumps(
                {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 1}}
            )
        )
        assert (
            json.loads(await socket.client_receive())["error"]["data"]["code"]
            == "request_cancelled"
        )
        await socket.client_send(
            json.dumps({"jsonrpc": "2.0", "method": "session.events.open", "id": 3})
        )
        _, successful_handshake = await clock.next()
        subscription = json.loads(await socket.client_receive())["result"]["streamId"]
        await stream_started.wait()
        with pytest.raises(RuntimeError, match="finished"):
            successful_handshake.reschedule(asyncio.get_running_loop().time())
        await socket.client_send(
            json.dumps(
                {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 3}}
            )
        )
        release_stream.set()
        message = json.loads(await socket.client_receive())
        assert message["params"] == {
            "streamId": subscription,
            "payload": "after handshake",
        }
        terminal = json.loads(await socket.client_receive())
        assert terminal["params"]["complete"] is True
        assert stream_stopped.is_set()


class SessionParams(CamelModel):
    session_id: str


class SessionEvent(CamelModel):
    value: str


class SessionMissing(Exception):
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id


SESSION_MISSING = Error(
    error=SessionMissing,
    status=404,
    code="session_missing",
    extensions_model=SessionParams,
    extensions=lambda error: SessionParams(session_id=error.session_id),
)


def session_service(raises):
    router = Router(namespace="session")

    @router.ws.stream(raises=raises)
    async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
        yield SessionEvent(value="first")
        raise SessionMissing(params.session_id)

    @router.ws.method(raises=[SESSION_MISSING])
    async def lookup() -> None: ...

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    return service


async def stream_failure(service):
    async with WebSocketTestClient(app_for(service), "/ws") as client:
        response = await client.request("session.events.open", {"sessionId": "abc"})
        _, first = await client.next_notification(timeout_seconds=1)
        _, terminal = await client.next_notification(timeout_seconds=1)
    assert first["payload"] == {"value": "first"}
    assert terminal["streamId"] == response["streamId"]
    assert terminal["complete"] is False
    return terminal["error"]


async def test_declared_subscription_failures_carry_the_problem() -> None:
    service = session_service([SESSION_MISSING])
    document = contract_of(service, title="Sessions").to_openrpc()
    subscription = document["x-canon-streams"][0]
    assert subscription["errors"][0]["x-canon-code"] == "session_missing"
    schema = document["components"]["schemas"]["SessionMissingProblem"]
    assert "sessionId" in schema["properties"]
    error = await stream_failure(service)
    assert error["code"] == -32000
    assert error["message"] == "Session missing"
    problem = error["data"]["problem"]
    assert problem["code"] == "session_missing"
    assert problem["sessionId"] == "abc"


async def test_undeclared_subscription_failures_are_internal_errors(caplog) -> None:
    service = session_service([])
    document = contract_of(service, title="Sessions").to_openrpc()
    assert "errors" not in document["x-canon-streams"][0]
    error = await stream_failure(service)
    assert error["data"]["code"] == "internal_error"
    assert error["message"] == "Internal error"
    assert (
        "WebSocket operation session.events raised undeclared error session_missing"
        in caplog.text
    )


async def test_subscription_params_notifications_and_cleanup() -> None:
    async with asyncio.timeout(10):
        router = Router(namespace="session")
        stopped = asyncio.Event()

        @router.ws.stream()
        async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
            try:
                yield SessionEvent(value=params.session_id)
                await asyncio.Future()
            finally:
                stopped.set()

        service = ServiceDefinition()
        service.socket("/ws", groups=[group_of(router)])
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(service, socket))
        await asyncio.sleep(0)
        await socket.client_send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "session.events.open",
                    "params": {"sessionId": "abc"},
                }
            )
        )
        response = json.loads(await asyncio.wait_for(socket.client_receive(), 1))
        subscription_id = response["result"]["streamId"]
        notification = json.loads(await asyncio.wait_for(socket.client_receive(), 1))
        assert notification == {
            "jsonrpc": "2.0",
            "method": "session.events",
            "params": {
                "streamId": subscription_id,
                "payload": {"value": "abc"},
            },
        }
        await socket.client_send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session.events.cancel",
                    "params": {"streamId": subscription_id},
                }
            )
        )
        assert (
            json.loads(await asyncio.wait_for(socket.client_receive(), 1))["result"]
            is None
        )
        await asyncio.wait_for(stopped.wait(), 1)
        stopped.clear()
        await socket.client_send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session.events.open",
                    "params": {"sessionId": "second"},
                }
            )
        )
        assert "result" in json.loads(
            await asyncio.wait_for(socket.client_receive(), 1)
        )
        await asyncio.wait_for(socket.client_receive(), 1)
        await socket.client_disconnect()
        await task
        assert stopped.is_set()


async def test_stream_limit_and_contract() -> None:
    async with asyncio.timeout(10):
        router = Router(namespace="session")

        @router.ws.stream()
        async def events(params: SessionParams) -> AsyncIterator[SessionEvent]:
            await asyncio.Future()
            yield SessionEvent(value=params.session_id)

        service = ServiceDefinition(limits=Limits(max_streams=1))
        service.socket("/ws", groups=[group_of(router)])
        document = contract_of(service, title="Session").to_openrpc()
        assert document["x-canon-streams"][0]["name"] == "session.events"
        socket = InMemorySocket("/ws")
        task = asyncio.create_task(serve(service, socket))
        await asyncio.sleep(0)
        for request_id in (1, 2):
            await socket.client_send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "session.events.open",
                        "params": {"sessionId": "abc"},
                    }
                )
            )
            response = json.loads(await asyncio.wait_for(socket.client_receive(), 1))
            assert ("result" in response) is (request_id == 1)
        await socket.client_disconnect()
        await task


def blocked_handshake_session(sending, release, responses):
    from fastapi_canon.websockets.dependencies import EmptyResolver
    from fastapi_canon.websockets.subscriptions import SubscriptionSession

    router = Router(namespace="session")

    @router.ws.stream()
    async def events() -> AsyncIterator[int]:
        await asyncio.Future()
        yield 1

    async def send(message):
        if json.loads(message)["id"] == 1:
            sending.set()
            await release.wait()
        responses.append(json.loads(message))

    return SubscriptionSession(
        group_of(router).protocol.subscriptions,
        EmptyResolver(),
        send,
        limit=1,
        server=server_for(router),
    )


def open_envelope(request_id):
    from fastapi_canon.websockets.envelopes import RequestEnvelope

    return RequestEnvelope(jsonrpc="2.0", id=request_id, method="session.events.open")


async def test_stream_limit_reserves_blocked_handshakes():
    sending, release, responses = asyncio.Event(), asyncio.Event(), []
    session = blocked_handshake_session(sending, release, responses)
    first = asyncio.create_task(session.handle(open_envelope(1)))
    async with asyncio.timeout(10), closed_after(session), cancelling(first):
        await asyncio.wait_for(sending.wait(), 1)
        await session.handle(open_envelope(2))
        assert responses[0]["error"]["data"]["code"] == "stream_limit"
        release.set()
        await first
        assert responses[-1]["result"] == {"streamId": "1"}


async def test_cancelled_blocked_handshake_releases_its_stream_slot():
    sending, release, responses = asyncio.Event(), asyncio.Event(), []
    session = blocked_handshake_session(sending, release, responses)
    first = asyncio.create_task(session.handle(open_envelope(1)))
    async with asyncio.timeout(10), closed_after(session), cancelling(first):
        await asyncio.wait_for(sending.wait(), 1)
        await session.handle(open_envelope(2))
        assert responses[0]["error"]["data"]["code"] == "stream_limit"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await session.handle(open_envelope(3))
        assert responses[-1]["result"] == {"streamId": "2"}


async def test_stream_cancel_is_idempotent_and_preserves_the_connection() -> None:
    router = Router(namespace="jobs")
    stopped = asyncio.Event()

    @router.ws.method()
    async def ping() -> str:
        return "pong"

    @router.ws.stream()
    async def progress() -> AsyncIterator[int]:
        try:
            yield 1
            await asyncio.Event().wait()
        finally:
            stopped.set()

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    async with (
        asyncio.timeout(5),
        WebSocketTestClient(app_for(service), "/ws") as client,
    ):
        opened = await client.request("jobs.progress.open")
        await client.next_notification()
        assert await client.request("jobs.progress.cancel", opened) is None
        assert await client.request("jobs.progress.cancel", opened) is None
        assert await client.request("jobs.ping") == "pong"
        assert stopped.is_set()


class RecordedScope:
    def __init__(self, order: list[str]) -> None:
        self._order = order

    async def resolve(self, dependency):
        raise LookupError(dependency)

    @asynccontextmanager
    async def enter_scope(self):
        try:
            yield self
        finally:
            self._order.append("scope_closed")


@pytest.mark.parametrize(
    ("exit_path", "terminals"),
    [("cancelled", []), ("send_fails", [False]), ("invalid_payload", [False])],
)
async def test_stream_cleanup_runs_before_its_scope_closes(exit_path, terminals):
    from fastapi_canon.websockets.envelopes import RequestEnvelope
    from fastapi_canon.websockets.subscriptions import SubscriptionSession

    order: list[str] = []
    sent = []
    settled = asyncio.Event()
    router = Router(namespace="jobs")

    @router.ws.stream()
    async def progress() -> AsyncIterator[int]:
        try:
            yield cast(int, "invalid" if exit_path == "invalid_payload" else 1)
        finally:
            order.append("handler_finally")

    async def send(message):
        params = json.loads(message).get("params", {})
        if "complete" in params:
            sent.append(params["complete"])
            settled.set()
        elif "payload" in params and exit_path == "send_fails":
            raise ConnectionError("send failed")
        elif "payload" in params:
            settled.set()
            await asyncio.Event().wait()

    session = SubscriptionSession(
        group_of(router).protocol.subscriptions,
        RecordedScope(order),
        send,
        limit=1,
        server=server_for(router),
    )
    async with asyncio.timeout(2), closed_after(session):
        await session.handle(
            RequestEnvelope(jsonrpc="2.0", id=1, method="jobs.progress.open")
        )
        await settled.wait()
    assert order == ["handler_finally", "scope_closed"]
    assert sent == terminals


@pytest.mark.parametrize("method", ["owners.save", "owners.updates.open"])
async def test_union_paths_use_only_wire_keys_and_indices(method: str) -> None:
    class PrivateOwner(CamelModel):
        account_number: int

    class PrivateTeam(CamelModel):
        team_id: int

    class Params(CamelModel):
        owners: list[PrivateOwner | PrivateTeam]

    router = Router(namespace="owners")

    @router.ws.method()
    async def save(params: Params) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    @router.ws.stream()
    async def updates(params: Params) -> AsyncIterator[SessionEvent]:
        yield SessionEvent(value="unexpected")

    service = ServiceDefinition()
    service.socket("/ws", groups=[group_of(router)])
    async with WebSocketTestClient(app_for(service), "/ws") as client:
        with pytest.raises(CallFailed) as failure:
            await client.request(method, {"owners": [{"accountNumber": "sensitive"}]})
    assert failure.value.code == "validation_error"
    assert "Private" not in str(failure.value)
    assert "sensitive" not in str(failure.value)
    assert {tuple(i["path"]) for i in failure.value.details["issues"]} == {
        ("params", "owners", 0, "accountNumber"),
        ("params", "owners", 0, "teamId"),
    }
