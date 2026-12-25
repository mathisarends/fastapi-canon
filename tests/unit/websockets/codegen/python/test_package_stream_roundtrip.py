import asyncio
import importlib
import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Self
from uuid import UUID

import pytest
from fastapi_canon import Inject, Router
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    Connection,
    ConnectionClose,
)
from fastapi_canon.websockets.codegen import PythonClientOptions
from fastapi_canon.websockets.connection import Disconnect
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.groups import binary_stream
from fastapi_canon.websockets.testing import (
    InMemoryClientSocket,
    InMemorySocketFactory,
)

from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websocket_runtime import write_python_runtime
from tests.fixtures.websockets import app_for

PACKAGE = "media_client"


class Recording:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.completed = False
        self.finished = asyncio.Event()


uploads = Router(namespace="uploads")
voice = Router(namespace="voice")


@binary_stream(group_of(uploads), "audio", input_media_type="audio/pcm")
async def upload_audio(
    frames: Inject[BinaryInput], recording: Inject[Recording]
) -> None:
    try:
        async for frame in frames:
            if frame == b"fail":
                raise RuntimeError("rejected frame")
            recording.frames.append(frame)
        recording.completed = True
    finally:
        recording.finished.set()


@binary_stream(
    group_of(voice), "media", media_type="audio/opus", input_media_type="audio/pcm"
)
async def media(
    voice_session_id: UUID,
    frames: Inject[BinaryInput],
    output: Inject[BinaryOutput],
    connection: Inject[Connection],
) -> None:
    if voice_session_id.int == 0:
        await connection.close(
            ConnectionClose.POLICY_VIOLATION, reason="Session has an owner"
        )
        return
    await output.send(b"ready")
    async for frame in frames:
        await output.send(frame.upper())
    await output.send(b"bye")


service = ServiceDefinition()
service.stream("/uploads/audio", upload_audio)
service.stream("/voice/{voice_session_id}/media", media)


@pytest.fixture(scope="module")
def client_package(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    root = tmp_path_factory.mktemp("stream_client")
    document = contract_of(
        service, title="Media", base_url="ws://localhost"
    ).to_openrpc()
    write_python_runtime(
        document,
        root / PACKAGE,
        PythonClientOptions(package=PACKAGE, client_name="MediaClient"),
    )
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    try:
        yield importlib.import_module(PACKAGE)
    finally:
        sys.path.remove(str(root))
        for name in [
            name
            for name in sys.modules
            if name == PACKAGE or name.startswith(f"{PACKAGE}.")
        ]:
            del sys.modules[name]


class LoopbackStream:
    def __init__(
        self,
        package: ModuleType,
        factory: InMemorySocketFactory,
        client: InMemoryClientSocket,
    ) -> None:
        self._package = package
        self._factory = factory
        self._client = client
        self.socket = client.server_socket

    @classmethod
    async def open(cls, package: ModuleType, url: str, recording: Recording) -> Self:
        factory = InMemorySocketFactory(app_for(service, recording))
        return cls(package, factory, await factory(url))

    async def receive(self) -> bytes:
        try:
            return await self._client.recv()
        except Disconnect:
            code, reason = self._client.close_code, self._client.close_reason
            if code == 1000:
                raise self._package.WebSocketClosedError("closed") from None
            failure = (
                self._package.WebSocketRefusedError
                if code == 1008
                else self._package.WebSocketFailedError
            )
            raise failure(code, reason) from None

    async def send(self, frame: bytes) -> None:
        await self._client.send(frame)

    async def end_input(self) -> None:
        end = self._package.BinaryInputEnd(type="end")
        await self._client.send(end.model_dump_json())

    async def aclose(self) -> None:
        await self._factory.close()


class UnusedTransport:
    async def aclose(self) -> None: ...


def _client(package: ModuleType, recording: Recording, opened: list | None = None):
    async def opener(endpoint):
        stream = await LoopbackStream.open(package, endpoint.url, recording)
        if opened is not None:
            opened.append((endpoint, stream))
        return stream

    return package.MediaClient.with_transports(UnusedTransport(), stream_opener=opener)


async def test_sink_sends_frames_and_ends_on_normal_exit(
    client_package: ModuleType,
) -> None:
    recording = Recording()
    opened: list = []
    client = _client(client_package, recording, opened)

    async with client.uploads.audio() as sink:
        assert isinstance(sink, client_package.BinarySender)
        await sink.send(b"one")
        await sink.send(memoryview(b"two"))

    endpoint, stream = opened[0]
    assert endpoint.direction == "client-to-server"
    assert endpoint.media_type is None
    assert endpoint.input_media_type == "audio/pcm"
    assert recording.frames == [b"one", b"two"]
    assert recording.completed
    assert stream.socket.closed == (ConnectionClose.NORMAL, "")


async def test_binary_upload_validates_the_timeout_before_ending_input(
    client_package: ModuleType,
) -> None:
    recording = Recording()
    client = _client(client_package, recording)
    async with client.uploads.audio() as sink:
        for invalid in (float("inf"), float("nan"), -1, True):
            with pytest.raises(ValueError, match="timeout_seconds"):
                await sink.end(timeout_seconds=invalid)
        await sink.send(b"ready")
        await sink.end(timeout_seconds=None)
    assert recording.frames == [b"ready"]
    assert recording.completed


async def test_explicit_upload_completion_is_not_read_again_on_exit(
    client_package: ModuleType,
) -> None:
    class Transport:
        completed = 0

        async def end_input(self): ...

        async def receive(self):
            self.completed += 1
            raise client_package.WebSocketClosedError("done")

        async def aclose(self): ...

    transport = Transport()
    async with client_package.BinarySender(transport) as sink:
        await sink.end(timeout_seconds=None)
    assert transport.completed == 1


async def test_sink_end_reports_server_failures(client_package: ModuleType) -> None:
    client = _client(client_package, Recording())

    with pytest.raises(client_package.WebSocketFailedError) as failure:
        async with client.uploads.audio() as sink:
            await sink.send(b"fail")

    assert failure.value.code == "internal_error"
    assert failure.value.close_code == 1011
    assert failure.value.reason == "internal_error"


async def test_sink_end_gives_up_when_the_server_never_closes(
    client_package: ModuleType,
) -> None:
    class SilentTransport:
        def __init__(self) -> None:
            self.closed = asyncio.Event()

        async def send(self, frame: bytes) -> None: ...

        async def end_input(self) -> None: ...

        async def receive(self) -> bytes:
            await self.closed.wait()
            raise client_package.WebSocketClosedError("closed")

        async def aclose(self) -> None:
            self.closed.set()

    transport = SilentTransport()

    async def opener(endpoint):
        return transport

    client = client_package.MediaClient.with_transports(
        UnusedTransport(), stream_opener=opener
    )

    with pytest.raises(client_package.BinaryStreamTimeoutError) as timeout:
        async with client.uploads.audio() as sink:
            await sink.end(timeout_seconds=0.01)

    assert timeout.value.code == "binary_stream_timeout"
    assert timeout.value.timeout_seconds == 0.01
    assert isinstance(timeout.value, TimeoutError)
    assert isinstance(timeout.value.__cause__, TimeoutError)
    assert transport.closed.is_set()


async def test_leaving_a_sink_with_an_exception_aborts_the_upload(
    client_package: ModuleType,
) -> None:
    recording = Recording()
    client = _client(client_package, recording)

    with pytest.raises(LookupError):
        async with client.uploads.audio() as sink:
            await sink.send(b"partial")
            await asyncio.sleep(0)
            raise LookupError

    await recording.finished.wait()
    assert recording.frames == [b"partial"]
    assert not recording.completed


async def test_duplex_streams_send_and_receive_concurrently(
    client_package: ModuleType,
) -> None:
    opened: list = []
    client = _client(client_package, Recording(), opened)
    session_id = UUID(int=1)

    async with client.voice.media(voice_session_id=str(session_id)) as duplex:
        assert isinstance(duplex, client_package.BinaryChannel)
        assert await duplex.receive() == b"ready"
        await duplex.send(b"hello")
        assert await duplex.receive() == b"HELLO"
        await duplex.end_input()
        with pytest.raises(client_package.WebSocketClosedError):
            await duplex.send(b"late")
        assert [frame async for frame in duplex] == [b"bye"]

    endpoint, _ = opened[0]
    assert endpoint.url == f"ws://localhost/voice/{session_id}/media"
    assert endpoint.direction == "bidirectional"
    assert endpoint.media_type == "audio/opus"


async def test_policy_violations_surface_as_refused_streams(
    client_package: ModuleType,
) -> None:
    client = _client(client_package, Recording())

    with pytest.raises(client_package.WebSocketRefusedError) as refused:
        async with client.voice.media(voice_session_id=str(UUID(int=0))) as duplex:
            await duplex.receive()

    assert refused.value.code == "websocket_refused"
    assert refused.value.close_code == 1008
    assert refused.value.reason == "Session has an owner"


async def test_openers_without_send_cannot_open_input_streams(
    client_package: ModuleType,
) -> None:
    class ReceiveOnly:
        closed = False

        async def receive(self) -> bytes:
            return b""

        async def aclose(self) -> None:
            self.closed = True

    transport = ReceiveOnly()

    async def opener(endpoint):
        return transport

    client = client_package.MediaClient.with_transports(
        UnusedTransport(), stream_opener=opener
    )

    with pytest.raises(client_package.WebSocketOpenerError, match="send"):
        async with client.uploads.audio():
            pass
    assert transport.closed
