import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import pytest
from fastapi_canon import Error, Inject, Router
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    Connection,
    ConnectionClose,
    Limits,
)
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.errors import ProtocolDefinitionError
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.streams import (
    InputEnded,
    StreamDirection,
)

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_for
from tests.unit.websockets.testing import (
    WebSocketTestClient,
    refused_handshake,
)


class Recording:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.completed = False
        self.released = asyncio.Event()


class MediaOwners:
    def __init__(self) -> None:
        self._owners: set[UUID] = set()
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def claim(self, key: UUID) -> AsyncGenerator[bool, None]:
        async with self._lock:
            claimed = key not in self._owners
            if claimed:
                self._owners.add(key)
        try:
            yield claimed
        finally:
            if claimed:
                self._owners.discard(key)


def _service(stream, path: str = "/stream", **options) -> ServiceDefinition:
    service = ServiceDefinition()
    service.stream(path, stream, **options)
    return service


def test_direction_is_derived_from_the_handler_signature() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def generated() -> AsyncIterator[bytes]:
        yield b""

    @binary_stream(group_of(router))
    async def pushed(output: Inject[BinaryOutput]) -> None: ...

    @binary_stream(group_of(router), input_media_type="audio/pcm")
    async def uploaded(frames: Inject[BinaryInput]) -> None: ...

    @binary_stream(group_of(router), media_type="audio/pcm")
    async def duplex(
        frames: Inject[BinaryInput], output: Inject[BinaryOutput]
    ) -> None: ...

    streams = {stream.name: stream for stream in group_of(router).freeze().streams}
    assert streams["media.generated"].direction is StreamDirection.SERVER_TO_CLIENT
    assert streams["media.pushed"].direction is StreamDirection.SERVER_TO_CLIENT
    assert streams["media.uploaded"].direction is StreamDirection.CLIENT_TO_SERVER
    assert streams["media.uploaded"].input_media_type == "audio/pcm"
    assert streams["media.duplex"].direction is StreamDirection.BIDIRECTIONAL
    assert streams["media.duplex"].input_media_type == "audio/pcm"
    assert streams["media.generated"].input_media_type is None


def test_generator_with_input_points_to_the_coroutine_form() -> None:
    router = Router(namespace="media")

    with pytest.raises(ProtocolDefinitionError, match=r"await output.send"):

        @binary_stream(group_of(router))
        async def invalid(frames: Inject[BinaryInput]) -> AsyncIterator[bytes]:
            yield b""


def test_input_media_type_requires_input() -> None:
    router = Router(namespace="media")

    with pytest.raises(ProtocolDefinitionError, match="input_media_type"):

        @binary_stream(group_of(router), input_media_type="audio/pcm")
        async def invalid() -> AsyncIterator[bytes]:
            yield b""


def test_coroutine_streams_need_binary_input_or_output() -> None:
    router = Router(namespace="media")

    with pytest.raises(ProtocolDefinitionError, match="BinaryInput and/or"):

        @binary_stream(group_of(router))
        async def invalid() -> None: ...


def test_stream_path_parameters_must_be_path_variables() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def upload(session_id: UUID, frames: Inject[BinaryInput]) -> None: ...

    with pytest.raises(ProtocolDefinitionError, match="session_id"):
        ServiceDefinition().stream("/uploads/{upload_id}", upload)


def test_stream_path_parameters_reject_models() -> None:
    router = Router(namespace="media")

    with pytest.raises(ProtocolDefinitionError, match="path variable"):

        @binary_stream(group_of(router))
        async def upload(session: Recording, frames: Inject[BinaryInput]) -> None:
            pass


def test_contract_describes_direction_and_input_media_type() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router), input_media_type="audio/pcm")
    async def upload(frames: Inject[BinaryInput]) -> None: ...

    @binary_stream(
        group_of(router), media_type="audio/opus", input_media_type="audio/pcm"
    )
    async def talk(
        frames: Inject[BinaryInput], output: Inject[BinaryOutput]
    ) -> None: ...

    service = ServiceDefinition()
    service.stream("/upload", upload)
    service.stream("/talk", talk)
    streams = {
        item["name"]: item
        for item in contract_of(
            service, title="Media", base_url="ws://localhost"
        ).binary_streams
    }

    assert dict(streams["media.upload"]) == {
        "name": "media.upload",
        "url": "ws://localhost/upload",
        "direction": "client-to-server",
        "inputMediaType": "audio/pcm",
        "frameType": "binary",
    }
    assert streams["media.talk"]["direction"] == "bidirectional"
    assert streams["media.talk"]["mediaType"] == "audio/opus"
    assert streams["media.talk"]["inputMediaType"] == "audio/pcm"


async def test_client_to_server_frames_arrive_in_order_until_end() -> None:
    router = Router(namespace="uploads")
    recording = Recording()

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput], target: Inject[Recording]) -> None:
        async for frame in frames:
            target.frames.append(frame)
        assert frames.ended
        with pytest.raises(InputEnded):
            await frames.receive()
        target.completed = True

    app = app_for(_service(upload), recording)
    async with WebSocketTestClient(app, "/stream") as client:
        await client.send_frame(b"one")
        await client.send_frame(bytearray(b"two"))
        await client.end_input()
        assert await client.closed() == (ConnectionClose.NORMAL, "")

    assert recording.frames == [b"one", b"two"]
    assert recording.completed


async def test_bidirectional_output_continues_after_input_end() -> None:
    router = Router(namespace="voice")

    @binary_stream(group_of(router))
    async def echo(frames: Inject[BinaryInput], output: Inject[BinaryOutput]) -> None:
        received = [frame async for frame in frames]
        await output.send(b"got " + b",".join(received))
        await output.send(memoryview(b"done"))

    async with WebSocketTestClient(app_for(_service(echo)), "/stream") as client:
        await client.send_frame(b"a")
        await client.send_frame(b"b")
        await client.end_input()
        assert await client.next_frame() == b"got a,b"
        assert await client.next_frame() == b"done"
        assert await client.closed() == (ConnectionClose.NORMAL, "")


async def test_bidirectional_input_and_output_run_concurrently() -> None:
    router = Router(namespace="voice")

    @binary_stream(group_of(router))
    async def echo(frames: Inject[BinaryInput], output: Inject[BinaryOutput]) -> None:
        async for frame in frames:
            await output.send(frame.upper())

    async with WebSocketTestClient(app_for(_service(echo)), "/stream") as client:
        await client.send_frame(b"a")
        assert await client.next_frame() == b"A"
        await client.send_frame(b"b")
        assert await client.next_frame() == b"B"
        await client.end_input()
        assert await client.closed() == (ConnectionClose.NORMAL, "")


async def test_push_based_output_without_input() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def ticks(output: Inject[BinaryOutput]) -> None:
        for value in (b"1", b"2"):
            await output.send(value)

    async with WebSocketTestClient(app_for(_service(ticks)), "/stream") as client:
        assert await client.next_frame() == b"1"
        assert await client.next_frame() == b"2"
        assert await client.closed() == (ConnectionClose.NORMAL, "")
        with pytest.raises(TypeError, match="send_frame"):
            await client.send_frame(b"x")


@pytest.mark.parametrize(
    ("frames", "expected"),
    [
        ((b"a", '{"type":"end"}', b"late"), "Binary input after end"),
        (('{"type":"stop"}',), "Unexpected text frame on a binary stream"),
        (("not json",), "Unexpected text frame on a binary stream"),
        (("{}",), "Unexpected text frame on a binary stream"),
        (('{"type":"end","reason":"x"}',), "Unexpected text frame"),
        (('{"type":"end"}', '{"type":"end"}'), "Unexpected text frame"),
    ],
)
async def test_invalid_input_is_a_protocol_error(frames, expected) -> None:
    router = Router(namespace="uploads")

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput]) -> None:
        async for _ in frames:
            pass
        await asyncio.Event().wait()

    async with WebSocketTestClient(app_for(_service(upload)), "/stream") as client:
        for frame in frames:
            await client.socket.client_send(frame)
        code, reason = await client.closed()

    assert code is ConnectionClose.PROTOCOL_ERROR
    assert reason.startswith(expected)


async def test_input_on_a_server_to_client_stream_is_a_protocol_error() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        await asyncio.Event().wait()
        yield b""

    async with WebSocketTestClient(app_for(_service(frames)), "/stream") as client:
        await client.socket.client_send('{"type":"end"}')
        assert await client.closed() == (
            ConnectionClose.PROTOCOL_ERROR,
            "Binary stream is server-to-client",
        )


async def test_oversized_input_frames_close_the_stream() -> None:
    router = Router(namespace="uploads")

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput]) -> None:
        async for _ in frames:
            pass

    app = app_for(_service(upload, limits=Limits(max_message_bytes=4)))
    async with WebSocketTestClient(app, "/stream") as client:
        await client.send_frame(b"12345")
        assert await client.closed() == (ConnectionClose.MESSAGE_TOO_BIG, "")


@pytest.mark.parametrize("code", [ConnectionClose.NORMAL, 1006])
async def test_disconnect_before_end_aborts_the_handler(code) -> None:
    router = Router(namespace="uploads")
    recording = Recording()

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput], target: Inject[Recording]) -> None:
        try:
            async for frame in frames:
                target.frames.append(frame)
            target.completed = True
        finally:
            target.released.set()

    app = app_for(_service(upload), recording)
    async with WebSocketTestClient(app, "/stream") as client:
        await client.send_frame(b"partial")
        await client.socket.client_disconnect(code)
        await client.closed()

    assert recording.released.is_set()
    assert recording.frames == [b"partial"]
    assert not recording.completed


async def test_reader_applies_backpressure_with_a_bounded_queue() -> None:
    router = Router(namespace="uploads")
    gate = asyncio.Event()
    received: list[bytes] = []

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput]) -> None:
        await gate.wait()
        received.extend([frame async for frame in frames])

    app = app_for(_service(upload, limits=Limits(max_queue_size=2)))
    async with WebSocketTestClient(app, "/stream") as client:
        for index in range(5):
            await client.send_frame(bytes([index]))
        await client.end_input()
        for _ in range(10):
            await asyncio.sleep(0)
        assert client.socket._incoming.qsize() == 3
        gate.set()
        assert await client.closed() == (ConnectionClose.NORMAL, "")

    assert received == [bytes([index]) for index in range(5)]


async def test_path_variables_are_validated_and_typed() -> None:
    router = Router(namespace="voice")
    seen: list[UUID] = []

    @binary_stream(group_of(router))
    async def media(voice_session_id: UUID, output: Inject[BinaryOutput]) -> None:
        seen.append(voice_session_id)
        await output.send(voice_session_id.bytes)

    app = app_for(_service(media, path="/voice/{voice_session_id}/media"))
    session_id = UUID(int=1)
    async with WebSocketTestClient(app, f"/voice/{session_id}/media") as client:
        assert await client.next_frame() == session_id.bytes
    assert seen == [session_id]

    refused = await refused_handshake(app, "/voice/not-a-uuid/media")
    assert refused.status_code == 404
    assert refused.problem.detail == "Invalid path variable"
    assert seen == [session_id]


async def test_ownership_recipe_refuses_a_second_connection() -> None:
    router = Router(namespace="voice")

    @binary_stream(group_of(router))
    async def media(
        voice_session_id: UUID,
        frames: Inject[BinaryInput],
        output: Inject[BinaryOutput],
        connection: Inject[Connection],
        owners: Inject[MediaOwners],
    ) -> None:
        async with owners.claim(voice_session_id) as claimed:
            if not claimed:
                await connection.close(
                    ConnectionClose.POLICY_VIOLATION,
                    reason="Voice session already has a media owner",
                )
                return
            async for frame in frames:
                await output.send(frame)

    app = app_for(
        _service(media, path="/voice/{voice_session_id}/media"), MediaOwners()
    )
    path = f"/voice/{UUID(int=1)}/media"
    async with (
        WebSocketTestClient(app, path) as first,
        WebSocketTestClient(app, path) as second,
    ):
        await first.send_frame(b"ping")
        assert await first.next_frame() == b"ping"
        assert await second.closed() == (
            ConnectionClose.POLICY_VIOLATION,
            "Voice session already has a media owner",
        )
        await first.send_frame(b"still")
        assert await first.next_frame() == b"still"

    async with WebSocketTestClient(app, path) as third:
        await third.send_frame(b"free")
        assert await third.next_frame() == b"free"


async def test_handler_failures_close_with_internal_error() -> None:
    router = Router(namespace="uploads")

    @binary_stream(group_of(router))
    async def upload(frames: Inject[BinaryInput]) -> None:
        await frames.receive()
        raise RuntimeError("boom")

    async with WebSocketTestClient(app_for(_service(upload)), "/stream") as client:
        await client.send_frame(b"x")
        assert await client.closed() == (
            ConnectionClose.INTERNAL_ERROR,
            "Internal error",
        )


async def test_stream_handler_can_request_a_close() -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames(connection: Inject[Connection]) -> AsyncIterator[bytes]:
        await connection.close(ConnectionClose.POLICY_VIOLATION, reason="Unavailable")
        yield b"never"

    async with WebSocketTestClient(app_for(_service(frames)), "/stream") as client:
        assert await client.closed() == (
            ConnectionClose.POLICY_VIOLATION,
            "Unavailable",
        )


class AccessRevoked(Exception):
    pass


@pytest.mark.parametrize(
    ("raises", "expected"),
    [
        pytest.param(
            [Error(error=AccessRevoked, status=403, code="access_revoked")],
            (ConnectionClose.POLICY_VIOLATION, "access_revoked"),
            id="client-error",
        ),
        pytest.param(
            [Error(error=AccessRevoked, status=503, code="media_paused")],
            (ConnectionClose.TRY_AGAIN_LATER, "media_paused"),
            id="unavailable",
        ),
        pytest.param(
            [Error(error=AccessRevoked, status=500, code="media_failed")],
            (ConnectionClose.INTERNAL_ERROR, "media_failed"),
            id="server-error",
        ),
        pytest.param(
            [],
            (ConnectionClose.INTERNAL_ERROR, "Internal error"),
            id="undeclared",
        ),
    ],
)
async def test_stream_failures_close_with_declared_errors(raises, expected) -> None:
    router = Router(namespace="media")

    @binary_stream(group_of(router))
    async def frames() -> AsyncIterator[bytes]:
        yield b"first"
        raise AccessRevoked("revoked")

    app = app_for(_service(frames, raises=raises))
    async with WebSocketTestClient(app, "/stream") as client:
        assert await client.next_frame() == b"first"
        assert await client.closed() == expected


async def test_output_after_close_raises_instead_of_hanging() -> None:
    router = Router(namespace="media")
    errors: list[Exception] = []

    @binary_stream(group_of(router))
    async def push(
        output: Inject[BinaryOutput], connection: Inject[Connection]
    ) -> None:
        await connection.close()
        try:
            await output.send(b"late")
        except Exception as error:  # noqa: BLE001 -- records whatever the closed output raises
            errors.append(error)

    async with WebSocketTestClient(app_for(_service(push)), "/stream") as client:
        assert await client.closed() == (ConnectionClose.NORMAL, "")

    assert len(errors) == 1


@pytest.mark.parametrize("endpoint", [BinaryInput, BinaryOutput])
def test_binary_endpoints_cannot_be_constructed_directly(
    endpoint: type[BinaryInput] | type[BinaryOutput],
) -> None:
    with pytest.raises(TypeError):
        endpoint()
