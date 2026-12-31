import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Mapping
from contextlib import suppress
from typing import Any, Protocol, Self

from .errors import error_from_response
from .internal import (
    ApiError,
    ProtocolError,
    WebSocketConnectError,
    WebSocketConnectionLostError,
    WebSocketError,
    WebSocketRequestTimeoutError,
    WebSocketStreamOverflowHandler,
    WebSocketTransportError,
)
from .internal.transport import (
    buffer_full,
    can_drop_payload,
    validate_request_metadata,
    validate_stream_options,
)

type JsonObject = dict[str, Any]
_STREAM_ENDED = object()
_CANCEL_SEND_TIMEOUT = 1.0
_MAX_CANCEL_SENDS = 128


class WebSocket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...

    async def close(self) -> None: ...


class WebSocketFactory(Protocol):
    def __call__(
        self,
        url: str,
        /,
        *,
        subprotocols: list[str] | None,
        additional_headers: Mapping[str, str] | None,
    ) -> Awaitable[WebSocket]: ...


class WebSocketTransport:
    def __init__(
        self,
        socket: WebSocket,
        *,
        request_timeout_seconds: float | None = 30.0,
        stream_queue_size: int = 100,
        stream_overflow: str = "error",
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
    ) -> None:
        validate_stream_options(stream_queue_size, stream_overflow)
        self._socket = socket
        self._request_timeout_seconds = request_timeout_seconds
        self._stream_messages: asyncio.Queue[object] = asyncio.Queue(stream_queue_size)
        self._stream_overflow = stream_overflow
        self._stream_listener = False
        self._on_stream_overflow = on_stream_overflow
        self._overflow_callback_failed = False
        self._dropped_stream_messages = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._sent: set[int] = set()
        self._next_request_id = 1
        self._closed = False
        self.closed: asyncio.Future[BaseException | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._answers: set[asyncio.Task[None]] = set()
        self._cancellations: set[asyncio.Task[None]] = set()
        self._reader = asyncio.create_task(self._receive())

    @classmethod
    async def open(
        cls,
        url: str,
        *,
        subprotocols: tuple[str, ...] = (),
        request_timeout_seconds: float | None = 30.0,
        stream_queue_size: int = 100,
        stream_overflow: str = "error",
        headers: Mapping[str, str] | None = None,
        socket_factory: WebSocketFactory | None = None,
        on_stream_overflow: WebSocketStreamOverflowHandler | None = None,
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
            ) -> WebSocket:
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
                url,
                subprotocols=list(subprotocols) or None,
                additional_headers=headers,
            )
        except ApiError:
            raise
        except Exception as error:
            raise WebSocketConnectError.from_exception(error) from error
        return cls(
            socket,
            request_timeout_seconds=request_timeout_seconds,
            stream_queue_size=stream_queue_size,
            stream_overflow=stream_overflow,
            on_stream_overflow=on_stream_overflow,
        )

    async def request(
        self,
        method: str,
        params: JsonObject | None = None,
        *,
        metadata: Mapping[str, str] | None = None,
    ) -> Any:
        if self._closed:
            raise WebSocketConnectionLostError.from_exception(
                self.closed.result() if self.closed.done() else None,
                sent=False,
                socket=self._socket,
            )
        request_id = self._next_request_id
        self._next_request_id += 1
        message: JsonObject = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
        }
        if params is not None:
            message["params"] = params
        if metadata is not None:
            message["meta"] = validate_request_metadata(metadata)
        try:
            frame = json.dumps(message, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError) as error:
            raise WebSocketTransportError(
                "WebSocket request parameters are not JSON serializable"
            ) from error
        response = asyncio.get_running_loop().create_future()
        self._pending[request_id] = response
        sending = True
        waiting = asyncio.timeout(self._request_timeout_seconds)
        try:
            async with waiting:
                self._sent.add(request_id)
                await self._socket.send(frame)
                sending = False
                return await asyncio.shield(response)
        except TimeoutError as error:
            if not waiting.expired():
                failure = WebSocketConnectionLostError.from_exception(
                    error, sent=True, socket=self._socket
                )
                await self._retire(failure)
                raise failure from error
            timeout = WebSocketRequestTimeoutError(
                method, self._request_timeout_seconds
            )
            if sending:
                await self._retire(
                    WebSocketConnectionLostError.from_exception(
                        timeout, sent=True, socket=self._socket
                    )
                )
            elif not response.done():
                self._cancel_request(request_id)
            raise timeout from error
        except asyncio.CancelledError as error:
            if sending:
                await self._retire(
                    WebSocketConnectionLostError.from_exception(
                        error, sent=True, socket=self._socket
                    )
                )
            elif not response.done():
                self._cancel_request(request_id)
            raise
        except ApiError:
            raise
        except Exception as error:
            failure = WebSocketConnectionLostError.from_exception(
                error, sent=True, socket=self._socket
            )
            await self._retire(failure)
            raise failure from error
        finally:
            self._pending.pop(request_id, None)
            self._sent.discard(request_id)
            if not response.done():
                response.cancel()
            elif not response.cancelled():
                response.exception()

    def _cancel_request(self, request_id: int) -> None:
        if self._closed or len(self._cancellations) >= _MAX_CANCEL_SENDS:
            return
        task = asyncio.create_task(self._send_cancellation(request_id))
        self._cancellations.add(task)
        task.add_done_callback(self._cancellations.discard)

    async def _send_cancellation(self, request_id: int) -> None:
        if self._closed:
            return
        try:
            async with asyncio.timeout(_CANCEL_SEND_TIMEOUT):
                await self._socket.send(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "$/cancelRequest",
                            "params": {"id": request_id},
                        },
                        separators=(",", ":"),
                    )
                )
        except Exception:  # noqa: BLE001 -- cancellation is best effort
            # Cancellation is best effort and never changes the caller's outcome.
            pass

    async def _retire(self, failure: WebSocketTransportError) -> None:
        if not self.closed.done():
            self.closed.set_result(failure)
        self._fail_pending(failure)
        with suppress(Exception):
            await self.aclose()

    def start_stream_messages(self) -> None:
        self._stream_listener = True

    @property
    def dropped_stream_messages(self) -> int:
        return self._dropped_stream_messages

    def _overflow(self) -> None:
        self._dropped_stream_messages += 1
        if self._on_stream_overflow is not None:
            try:
                self._on_stream_overflow(
                    None, self._dropped_stream_messages, "transport"
                )
            except Exception:
                if not self._overflow_callback_failed:
                    logging.getLogger(__name__).exception(
                        "WebSocket overflow callback failed"
                    )
                    self._overflow_callback_failed = True

    async def stream_messages(self) -> AsyncIterator[JsonObject]:
        self._stream_listener = True
        while True:
            item = await self._stream_messages.get()
            if item is _STREAM_ENDED:
                return
            if isinstance(item, BaseException):
                if isinstance(item, WebSocketError):
                    raise item
                raise WebSocketTransportError(
                    "The WebSocket message stream failed"
                ) from item
            assert isinstance(item, dict)
            yield item

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        failure = None
        try:
            for task in tuple(self._cancellations):
                task.cancel()
            await asyncio.gather(*self._cancellations, return_exceptions=True)
            await self._socket.close()
        except Exception as error:
            failure = WebSocketConnectionLostError.from_exception(
                error, sent=False, socket=self._socket
            )
            raise failure from error
        finally:
            for task in (self._reader, *self._answers, *self._cancellations):
                task.cancel()
            await asyncio.gather(
                self._reader,
                *self._answers,
                *self._cancellations,
                return_exceptions=True,
            )
            self._fail_pending(
                failure
                or WebSocketConnectionLostError(
                    sent=bool(self._sent), reason="The WebSocket transport was closed"
                )
            )
            if not self.closed.done():
                self.closed.set_result(failure)

    async def _receive(self) -> None:
        failure: BaseException | None = None
        try:
            while True:
                message = self._decode(await self._socket.recv())
                if "id" in message and isinstance(message.get("method"), str):
                    answer = asyncio.create_task(self._answer(message))
                    self._answers.add(answer)
                    answer.add_done_callback(self._answers.discard)
                elif "id" in message:
                    self._resolve_response(message)
                elif isinstance(message.get("method"), str):
                    params = message.get("params")
                    if (
                        not self._stream_listener
                        or not isinstance(params, dict)
                        or not isinstance(params.get("streamId"), str)
                    ):
                        continue
                    if await buffer_full(self._stream_messages):
                        oldest = self._stream_messages.get_nowait()
                        self._overflow()
                        if self._stream_overflow == "error" or not can_drop_payload(
                            oldest
                        ):
                            while not self._stream_messages.empty():
                                self._stream_messages.get_nowait()
                            raise WebSocketTransportError(
                                "The message stream queue overflowed",
                                code="stream_overflow",
                            )
                    self._stream_messages.put_nowait(message)
                else:
                    raise WebSocketTransportError("Invalid JSON-RPC message")
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            return
        except Exception as error:  # noqa: BLE001 -- reader failures fail every pending call
            failure = (
                error
                if isinstance(error, WebSocketError)
                else WebSocketConnectionLostError.from_exception(
                    error, sent=bool(self._sent), socket=self._socket
                )
            )
            self._closed = True
            self._fail_pending(failure)
        finally:
            if failure is not None:
                for task in (*self._answers, *self._cancellations):
                    task.cancel()
                await asyncio.gather(
                    *self._answers, *self._cancellations, return_exceptions=True
                )
                with suppress(Exception):
                    await self._socket.close()
            self._finish_stream_messages(failure)
            if not self.closed.done():
                self.closed.set_result(failure)

    async def _answer(self, message: JsonObject) -> None:
        valid_metadata = True
        if "meta" in message:
            try:
                validate_request_metadata(message["meta"])
            except ValueError:
                valid_metadata = False
        if not valid_metadata:
            response: JsonObject = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32600,
                    "message": "Invalid request",
                    "data": {"code": "invalid_request", "details": None},
                },
            }
        else:
            response = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32601,
                    "message": "Method not found",
                    "data": {
                        "code": "method_not_found",
                        "details": {"method": message["method"]},
                    },
                },
            }
        if not self._closed:
            await self._socket.send(json.dumps(response, separators=(",", ":")))

    @staticmethod
    def _decode(raw: str | bytes) -> JsonObject:
        try:
            message = json.loads(raw)
        except (
            TypeError,
            ValueError,
            RecursionError,
        ) as error:
            raise WebSocketTransportError(
                "The WebSocket returned invalid JSON"
            ) from error
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise WebSocketTransportError("Invalid JSON-RPC message")
        return message

    def _resolve_response(self, message: JsonObject) -> None:
        request_id = message["id"]
        if not isinstance(request_id, int) or isinstance(request_id, bool):
            raise WebSocketTransportError("JSON-RPC response IDs must be integers")
        if ("result" in message) == ("error" in message):
            raise WebSocketTransportError(
                "JSON-RPC response must have one result or error"
            )
        error = message.get("error")
        if "error" in message and (
            not isinstance(error, dict)
            or not isinstance(error.get("code"), int)
            or isinstance(error.get("code"), bool)
            or not isinstance(error.get("message"), str)
        ):
            raise WebSocketTransportError("Invalid JSON-RPC response error")
        response = self._pending.get(request_id)
        if response is None or response.done():
            return
        if isinstance(error, dict):
            data = error.get("data")
            try:
                mapped = error_from_response(
                    int(error.get("code", 0)),
                    str(data.get("code", "")) if isinstance(data, dict) else "",
                    str(error.get("message", "Remote WebSocket error")),
                    data.get("details") if isinstance(data, dict) else None,
                    data.get("problem") if isinstance(data, dict) else None,
                )
            except ProtocolError as exc:
                response.set_exception(exc)
            else:
                response.set_exception(mapped)
        elif "result" in message:
            response.set_result(message["result"])
        else:
            raise WebSocketTransportError("JSON-RPC response has no result or error")

    def _fail_pending(self, error: BaseException) -> None:
        for request_id, response in self._pending.items():
            if not response.done():
                response.set_exception(
                    WebSocketConnectionLostError.from_exception(
                        error, sent=request_id in self._sent, socket=self._socket
                    )
                    if isinstance(error, WebSocketConnectionLostError)
                    else error
                )
        self._pending.clear()
        self._sent.clear()

    def _finish_stream_messages(self, failure: BaseException | None) -> None:
        if self._stream_messages.full():
            self._stream_messages.get_nowait()
        self._stream_messages.put_nowait(failure or _STREAM_ENDED)
