import asyncio

import pytest
from fastapi import FastAPI

from fastapi_canon import Composition, Error, Feature, Router, WebSocket, gate, public
from fastapi_canon.testing import (
    InMemorySocketFactory,
    SocketFaults,
    WebSocketTestClient,
)
from fastapi_canon.websockets import ConnectionClose, Disconnect
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.testing import HandshakeRejected, InMemorySocket
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_for

control_router = Router(requires=public, namespace="control")


@control_router.ws.method(name="ping")
async def ping() -> None:
    return None


service = ServiceDefinition()
service.socket("/rooms", groups=[group_of(control_router)], name="rooms")


async def test_requests_reach_the_endpoint() -> None:
    async with WebSocketTestClient(app_for(service), "/rooms") as client:
        assert await client.request("control.ping") is None


async def test_notification_timeout() -> None:
    async with WebSocketTestClient(app_for(service), "/rooms") as client:
        with pytest.raises(TimeoutError):
            await client.next_notification(timeout_seconds=0.01)


async def test_reading_a_frame_requires_a_stream_endpoint() -> None:
    async with WebSocketTestClient(app_for(service), "/rooms") as client:
        with pytest.raises(TypeError, match="only available for binary streams"):
            await client.next_frame()


def direction(socket, side):
    if side == "client":
        return socket.client_to_server, socket.client.send, socket.receive
    return socket.server_to_client, socket.send, socket.client.recv


@pytest.mark.parametrize("side", ["client", "server"])
@pytest.mark.parametrize(
    ("code", "expected_close"),
    [(1006, ConnectionClose.OTHER), (1008, ConnectionClose.POLICY_VIOLATION)],
)
async def test_drop_after_frames_preserves_close_information(
    side, code, expected_close
):
    faults = SocketFaults(drop_after=2, close_code=code, reason="injected drop")
    socket = InMemorySocket(
        "/ws", **{f"{side}_to_{'server' if side == 'client' else 'client'}": faults}
    )
    _, send, receive = direction(socket, side)
    await send("one")
    await send("two")
    assert await receive() == "one"
    assert await receive() == "two"
    for _ in range(2):
        with pytest.raises(Disconnect) as raised:
            await receive()
        assert raised.value.code is expected_close
        assert raised.value.raw_close_code == code
        assert raised.value.reason == "injected drop"
    assert socket.client.close_code == code
    assert socket.client.close_reason == "injected drop"
    assert socket.closed is None


@pytest.mark.parametrize("side", ["client", "server"])
async def test_drop_predicate_disconnects_both_views(side):
    socket = InMemorySocket("/ws")
    faults, send, _ = direction(socket, side)
    faults.drop_when = lambda frame: frame == "drop"
    faults.close_code = 1011
    faults.reason = "predicate"
    with pytest.raises(Disconnect):
        await send("drop")
    for receive in (socket.receive, socket.client.recv):
        with pytest.raises(Disconnect) as raised:
            await receive()
        assert raised.value.raw_close_code == 1011
        assert raised.value.reason == "predicate"


@pytest.mark.parametrize("side", ["client", "server"])
async def test_held_frames_are_released_in_order_without_blocking_send(side):
    socket = InMemorySocket("/ws")
    faults, send, receive = direction(socket, side)
    faults.hold()
    await send("one")
    await send(b"two")
    await faults.held.wait()
    assert faults.held_count == 2
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await receive()
    faults.release()
    assert await receive() == "one"
    assert await receive() == b"two"
    assert faults.held_count == 0


@pytest.mark.parametrize("side", ["client", "server"])
async def test_half_open_discards_only_one_direction(side):
    socket = InMemorySocket("/ws")
    faults, send, receive = direction(socket, side)
    faults.half_open = True
    await send("lost")
    assert socket.disconnect_error is None
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0):
            await receive()
    _, reverse_send, reverse_receive = direction(
        socket, "server" if side == "client" else "client"
    )
    await reverse_send("live")
    assert await reverse_receive() == "live"
    faults.half_open = False
    await send("restored")
    assert await receive() == "restored"


@pytest.mark.parametrize("side", ["client", "server"])
async def test_blocked_send_can_be_cancelled_or_released(side):
    async with asyncio.timeout(10):
        baseline = asyncio.all_tasks()
        socket = InMemorySocket("/ws")
        faults, send, receive = direction(socket, side)
        faults.block()
        sending = asyncio.create_task(send("cancelled"))
        await faults.blocked.wait()
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        faults.unblock()
        await send("sent")
        assert await receive() == "sent"
        assert asyncio.all_tasks() == baseline


@pytest.mark.parametrize("side", ["client", "server"])
async def test_disconnect_cleans_held_frames_and_wakes_blocked_sends(side):
    async with asyncio.timeout(10):
        baseline = asyncio.all_tasks()
        socket = InMemorySocket("/ws")
        faults, send, receive = direction(socket, side)
        faults.hold()
        await send("held")
        faults.block()
        sending = asyncio.create_task(send("blocked"))
        await faults.blocked.wait()
        await socket.client_disconnect(1006, "abrupt")
        with pytest.raises(Disconnect):
            await sending
        faults.release()
        assert faults.held_count == 0
        with pytest.raises(Disconnect):
            await receive()
        assert asyncio.all_tasks() == baseline


class ControlledClock:
    def __init__(self):
        self.waiting = asyncio.Queue()

    async def sleep(self, duration):
        ready = asyncio.get_running_loop().create_future()
        self.waiting.put_nowait((duration, ready))
        await ready


@pytest.mark.parametrize("side", ["client", "server"])
async def test_fixed_and_per_frame_delay_use_the_injected_clock_and_cleanup(side):
    async with asyncio.timeout(10):
        baseline = asyncio.all_tasks()
        clock = ControlledClock()
        socket = InMemorySocket("/ws")
        faults, send, receive = direction(socket, side)
        faults.sleep = clock.sleep
        for delay in (2.0, lambda frame: len(frame) / 2):
            faults.delay = delay
            sending = asyncio.create_task(send("test"))
            duration, ready = await clock.waiting.get()
            assert duration == 2.0
            ready.set_result(None)
            await sending
            assert await receive() == "test"
        sending = asyncio.create_task(send("discard"))
        _, ready = await clock.waiting.get()
        await socket.client_disconnect()
        with pytest.raises(Disconnect):
            await sending
        assert ready.cancelled()
        assert asyncio.all_tasks() == baseline


async def test_server_close_code_and_reason_reach_the_client_adapter():
    socket = InMemorySocket("/ws")
    await socket.close(ConnectionClose.INTERNAL_ERROR, "server failure")
    with pytest.raises(Disconnect) as raised:
        await socket.client.recv()
    assert raised.value.code == ConnectionClose.INTERNAL_ERROR
    assert socket.client.close_code == 1011
    assert socket.client.close_reason == "server failure"


async def test_factory_scripts_handshake_rejection_and_repeated_connections():
    baseline = asyncio.all_tasks()
    configured = []

    def configure(socket, attempt):
        configured.append(attempt)
        socket.server_to_client.hold()

    app = app_for(service)
    async with InMemorySocketFactory(app, configure=configure) as factory:
        factory.reject_next(status=401, reason="expired")
        factory.reject_next(close_code=1008, reason="policy")
        for expected in (401, 1008):
            with pytest.raises(HandshakeRejected) as raised:
                await factory("ws://test/rooms")
            assert (raised.value.status_code or raised.value.close_code) == expected
        for _ in range(2):
            client = await factory(
                "ws://test/rooms", additional_headers={"Authorization": "test"}
            )
            assert client.server_socket.accepted
            assert client.server_socket.handshake.headers["Authorization"] == "test"
            await client.close()
        assert configured == [3, 4]
        assert factory.attempts == 4
    assert asyncio.all_tasks() == baseline


class Login:
    pass


def control_app(requires):
    control = Router(namespace="control", websocket=WebSocket("/ws", requires=requires))
    feature = Feature(name="control", routers=[control])
    return Composition(websocket=WebSocket(requires=public), features=[feature]).build(
        FastAPI()
    )


async def test_factory_cancellation_during_handshake_leaves_no_tasks():
    async with asyncio.timeout(10):
        baseline = asyncio.all_tasks()
        entered = asyncio.Event()

        @gate()
        async def open_session() -> Login:
            entered.set()
            await asyncio.Event().wait()
            return Login()

        async with InMemorySocketFactory(control_app(open_session)) as factory:
            connecting = asyncio.create_task(factory("ws://test/ws"))
            await entered.wait()
            connecting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await connecting
        assert asyncio.all_tasks() == baseline


async def test_factory_preserves_actual_server_handshake_rejections():
    denied = Error(error=PermissionError, status=403, code="access_denied", detail=str)

    @gate(raises=[denied])
    async def allowed() -> bool:
        raise PermissionError("not allowed")

    app = control_app(allowed)
    async with InMemorySocketFactory(app) as factory:
        with pytest.raises(HandshakeRejected) as raised:
            await factory("ws://test/ws")
        assert raised.value.status_code == 403
        assert raised.value.close_code == 1008
        assert raised.value.reason == "access_denied"
        assert raised.value.problem.detail == "not allowed"


@pytest.mark.parametrize("failure", [Disconnect(1006), ConnectionResetError()])
async def test_peer_departure_during_accept_finishes_the_unopened_session(failure):
    app = app_for(service)
    sent = []

    async def leaving(scope, receive, send):
        async def send_frame(message):
            sent.append(message["type"])
            await factory.sockets[-1].client_disconnect(1006)
            raise failure

        await app(scope, receive, send_frame)

    async with InMemorySocketFactory(leaving) as factory:
        with pytest.raises(Disconnect) as lost:
            await factory("ws://test/rooms")
        assert lost.value.raw_close_code == 1006
        assert not factory.sockets[-1].accepted
    assert sent == ["websocket.accept"]
