import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict

from .internal import (
    BinaryStreamTimeoutError,
    WebSocketClosedError,
    WebSocketConnectError,
    WebSocketConnectionVariable,
    WebSocketFailedError,
    WebSocketOpenerError,
    WebSocketRefusedError,
    WebSocketTransportError,
    resolve_url_template,
)


class BinaryStreamName(StrEnum):
    BROWSER_SCREENCAST_FRAMES = "browser.screencast.frames"
    BROWSER_SCREENCAST_CONTROL = "browser.screencast.control"
    BROWSER_SCREENCAST_UPLOAD = "browser.screencast.upload"


type BinaryStreamDirection = Literal[
    "server-to-client", "client-to-server", "bidirectional"
]


@dataclass(frozen=True, slots=True)
class BinaryStreamEndpoint:
    name: BinaryStreamName
    url: str
    media_type: str | None = None
    subprotocols: tuple[str, ...] = ()
    direction: BinaryStreamDirection = "server-to-client"
    input_media_type: str | None = None


@dataclass(frozen=True, slots=True)
class BinaryStreamInfo:
    """One declared binary stream, before its variables are filled in."""

    name: BinaryStreamName
    url: str
    media_type: str | None = None
    direction: BinaryStreamDirection = "server-to-client"
    subprotocols: tuple[str, ...] = ()
    variables: Mapping[str, WebSocketConnectionVariable] = field(default_factory=dict)
    input_media_type: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "variables", MappingProxyType(dict(self.variables)))


def resolve_stream_endpoint(
    stream: BinaryStreamInfo,
    connected: Mapping[str, object] | None = None,
    values: Mapping[str, object] | None = None,
    query: Mapping[str, object] | None = None,
) -> BinaryStreamEndpoint:
    """Fill the URL from the call's values, then the client's connect values."""
    supplied = {
        **{
            name: value
            for name, value in (connected or {}).items()
            if name in stream.variables
        },
        **{name: value for name, value in (values or {}).items() if value is not None},
    }
    return BinaryStreamEndpoint(
        name=stream.name,
        url=resolve_url_template(
            f"binary stream {stream.name.value!r}",
            stream.url,
            stream.variables,
            supplied,
            query=query,
        ),
        media_type=stream.media_type,
        subprotocols=stream.subprotocols,
        direction=stream.direction,
        input_media_type=stream.input_media_type,
    )


class BinaryInputEnd(BaseModel):
    """The text message that ends a binary stream's input; output keeps flowing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["end"]


class BinaryStreamTransport(Protocol):
    async def receive(self) -> bytes: ...

    async def aclose(self) -> None: ...


class BinaryInputTransport(BinaryStreamTransport, Protocol):
    """A binary stream transport that can also send frames to the server."""

    async def send(self, frame: bytes) -> None: ...

    async def end_input(self) -> None: ...


type BinaryStreamOpener = Callable[
    [BinaryStreamEndpoint], Awaitable[BinaryStreamTransport]
]


class _ManagedBinaryStream(Protocol):
    async def __aenter__(self) -> Self: ...

    async def __aexit__(self, error_type: object, *args: object) -> None: ...


class BinaryReceiver:
    """Receives the frames of a server-to-client binary stream."""

    def __init__(self, transport: BinaryStreamTransport) -> None:
        self._transport = transport

    async def receive(self) -> bytes:
        return await self._transport.receive()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> bytes:
        try:
            return await self.receive()
        except WebSocketClosedError:
            raise StopAsyncIteration from None

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, error_type: object, *args: object) -> None:
        await self.aclose()


class BinaryChannel(BinaryReceiver):
    """Sends and receives frames concurrently on a bidirectional binary stream."""

    def __init__(self, transport: BinaryInputTransport) -> None:
        super().__init__(transport)
        self._input = transport
        self._input_ended = False

    async def send(self, frame: bytes | bytearray | memoryview) -> None:
        """Send one frame; waits while the transport applies backpressure."""
        if self._input_ended:
            raise WebSocketClosedError("The binary input already ended")
        await self._input.send(bytes(frame))

    async def end_input(self) -> None:
        """Tell the server that no more frames follow; output keeps flowing."""
        if self._input_ended:
            raise WebSocketClosedError("The binary input already ended")
        self._input_ended = True
        await self._input.end_input()


class BinarySender:
    """Sends the frames of a client-to-server binary stream.

    Leaving ``async with`` normally ends the input and waits for the server's
    close; leaving it with an exception aborts the binary stream instead.
    """

    def __init__(self, transport: BinaryInputTransport) -> None:
        self._transport = transport
        self._input_ended = False
        self._completed = False
        self._closed = False
        self._end_lock = asyncio.Lock()
        self._failure: Exception | None = None

    async def send(self, frame: bytes | bytearray | memoryview) -> None:
        """Send one frame; waits while the transport applies backpressure."""
        if self._closed or self._input_ended:
            raise WebSocketClosedError("The binary input already ended")
        await self._transport.send(bytes(frame))

    async def end(self, *, timeout_seconds: float | None = 30.0) -> None:
        """End the input and wait until the server accepted it by closing.

        Raises ``BinaryStreamTimeoutError`` after ``timeout_seconds``.
        Pass ``None`` to wait without a limit.
        """
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isfinite(timeout_seconds)
            or timeout_seconds < 0
        ):
            raise ValueError("timeout_seconds must be finite and nonnegative or None")
        timer = asyncio.timeout(timeout_seconds)
        try:
            async with timer, self._end_lock:
                if self._completed:
                    return
                if self._failure is not None:
                    raise self._failure
                if self._closed:
                    raise WebSocketClosedError("The upload was aborted")
                try:
                    await self._complete()
                except Exception as error:
                    self._failure = error
                    raise
        except TimeoutError as exc:
            if not timer.expired() or timeout_seconds is None:
                raise
            raise BinaryStreamTimeoutError(timeout_seconds) from exc

    async def _complete(self) -> None:
        if not self._input_ended:
            self._input_ended = True
            try:
                await self._transport.end_input()
            except asyncio.CancelledError:
                self._failure = WebSocketClosedError(
                    "Upload completion was interrupted"
                )
                raise
        if self._closed:
            raise WebSocketClosedError("The upload was aborted")
        try:
            await self._transport.receive()
        except WebSocketClosedError:
            if self._closed:
                raise WebSocketClosedError("The upload was aborted") from None
            self._completed = True
            return
        raise WebSocketTransportError(
            "The server sent a frame on a client-to-server binary stream"
        )

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self._transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, error_type: object, *args: object) -> None:
        try:
            if error_type is None:
                await self.end()
        finally:
            await self.aclose()


@asynccontextmanager
async def open_binary_stream[StreamT: _ManagedBinaryStream](
    endpoint: BinaryStreamEndpoint,
    opener: BinaryStreamOpener | None,
    stream_type: Callable[[Any], StreamT],
) -> AsyncGenerator[StreamT, None]:
    """Open a binary stream for one ``async with`` block and close it when it ends."""
    if opener is None:
        raise WebSocketOpenerError(
            "No binary stream opener configured; pass stream_opener=..."
        )
    transport = await opener(endpoint)
    if endpoint.direction != "server-to-client" and not (
        hasattr(transport, "send") and hasattr(transport, "end_input")
    ):
        await transport.aclose()
        raise WebSocketOpenerError(
            f"The binary stream {endpoint.name.value!r} sends frames, "
            "but its opener returned a transport without send() "
            "and end_input()"
        )
    async with stream_type(transport) as stream:
        yield stream


class BinaryWebSocket(Protocol):
    async def recv(self) -> str | bytes: ...

    async def send(self, message: str | bytes) -> None: ...

    async def close(self) -> None: ...


class BinaryWebSocketFactory(Protocol):
    def __call__(
        self,
        url: str,
        /,
        *,
        subprotocols: list[str] | None,
        additional_headers: Mapping[str, str] | None,
    ) -> Awaitable[BinaryWebSocket]: ...


class BinaryWebSocketStream:
    def __init__(self, socket: BinaryWebSocket) -> None:
        self._socket = socket
        self._closed = False
        self._upload = False

    @classmethod
    async def open(
        cls,
        endpoint: BinaryStreamEndpoint,
        *,
        headers: Mapping[str, str] | None = None,
        socket_factory: BinaryWebSocketFactory | None = None,
    ) -> Self:
        if socket_factory is None:
            try:
                from websockets.asyncio.client import connect
                from websockets.typing import Subprotocol
            except ImportError as error:
                raise WebSocketConnectError(
                    "Generated WebSocket clients require the 'websockets' package",
                    permanent=True,
                ) from error

            async def connect_socket(
                url: str,
                /,
                *,
                subprotocols: list[str] | None,
                additional_headers: Mapping[str, str] | None,
            ) -> BinaryWebSocket:
                return await connect(
                    url,
                    subprotocols=(
                        [Subprotocol(value) for value in subprotocols]
                        if subprotocols is not None
                        else None
                    ),
                    additional_headers=additional_headers,
                )

            socket_factory = connect_socket
        try:
            socket = await socket_factory(
                endpoint.url,
                subprotocols=list(endpoint.subprotocols) or None,
                additional_headers=headers,
            )
        except WebSocketConnectError:
            raise
        except Exception as error:
            raise WebSocketConnectError.from_exception(error) from error
        stream = cls(socket)
        stream._upload = endpoint.direction == "client-to-server"
        return stream

    async def receive(self) -> bytes:
        if self._closed:
            raise WebSocketClosedError("The binary stream is closed")
        try:
            frame = await self._socket.recv()
        except Exception as error:
            self._raise_closed(error)
            raise
        if not isinstance(frame, bytes):
            raise WebSocketTransportError("The binary WebSocket returned a text frame")
        return frame

    async def send(self, frame: bytes) -> None:
        if self._closed:
            raise WebSocketClosedError("The binary stream is closed")
        try:
            await self._socket.send(frame)
        except Exception as error:
            self._raise_closed(error)
            raise

    async def end_input(self) -> None:
        if self._closed:
            raise WebSocketClosedError("The binary stream is closed")
        try:
            await self._socket.send(BinaryInputEnd(type="end").model_dump_json())
        except Exception as error:
            self._raise_closed(error)
            raise

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._socket.close()

    def _raise_closed(self, error: Exception) -> None:
        try:
            from websockets.exceptions import ConnectionClosed, ConnectionClosedOK
        except ImportError:
            return
        if not isinstance(error, ConnectionClosed):
            return
        self._closed = True
        close = error.rcvd
        code = 1006 if close is None else close.code
        if isinstance(error, ConnectionClosedOK) and (not self._upload or code == 1000):
            raise WebSocketClosedError("The server closed the binary stream") from None
        reason = "" if close is None else close.reason
        failure = WebSocketRefusedError if code == 1008 else WebSocketFailedError
        raise failure(code, reason) from error


BINARY_STREAMS: Mapping[BinaryStreamName, BinaryStreamInfo] = {
    BinaryStreamName.BROWSER_SCREENCAST_FRAMES: BinaryStreamInfo(
        name=BinaryStreamName.BROWSER_SCREENCAST_FRAMES,
        url="{baseUrl}/browser/screencast",
        media_type="image/jpeg",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
    ),
    BinaryStreamName.BROWSER_SCREENCAST_CONTROL: BinaryStreamInfo(
        name=BinaryStreamName.BROWSER_SCREENCAST_CONTROL,
        url="{baseUrl}/browser/screencast/control",
        media_type="image/jpeg",
        direction="bidirectional",
        input_media_type="application/x-input-event",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
    ),
    BinaryStreamName.BROWSER_SCREENCAST_UPLOAD: BinaryStreamInfo(
        name=BinaryStreamName.BROWSER_SCREENCAST_UPLOAD,
        url="{baseUrl}/browser/screencast/upload",
        direction="client-to-server",
        input_media_type="video/webm",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
    ),
}
