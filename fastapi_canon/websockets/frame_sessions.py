from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import nullcontext, suppress
from typing import Any, Protocol

from pydantic import ValidationError

from .connection import (
    REJECTION_CLOSES,
    Connection,
    Disconnect,
    Limits,
    RpcConnectionClose,
)
from .constants import LOGGER_NAME
from .endpoints import RpcSocketEndpoint, RpcStreamEndpoint
from .errors import RpcError, bind_contracts, contract_for
from .handshakes import AcceptedConnection, map_rejection
from .middleware import record_error
from .sockets import MessageType, Socket
from .streams import BinaryInput, BinaryOutput, RpcInputEndMessage, RpcStreamClose

logger: logging.Logger = logging.getLogger(LOGGER_NAME)


class ClosableSession(Protocol):
    """A stream or socket session whose close the server or the peer can request."""

    close_event: asyncio.Event
    close_value: tuple[RpcConnectionClose, str]
    client_closed: bool
    connection: Connection


def request_session_close(
    session: ClosableSession,
    code: RpcConnectionClose,
    reason: str,
    *,
    raw_close_code: int | None,
) -> None:
    if not session.close_event.is_set() or (
        not session.client_closed
        and session.close_value[0] == RpcConnectionClose.NORMAL
        and (code != RpcConnectionClose.NORMAL)
    ):
        session.close_value = (code, reason)
        session.connection.record_close(code, reason, raw_close_code)
        session.close_event.set()


def leaf_exceptions(error: Exception) -> list[Exception]:
    if isinstance(error, ExceptionGroup):
        leaves: list[Exception] = []
        for item in error.exceptions:
            leaves.extend(leaf_exceptions(item))
        return leaves
    return [error]


def is_input_end(frame: str) -> bool:
    try:
        RpcInputEndMessage.model_validate_json(frame)
    except ValidationError:
        return False
    return True


class StreamSession:
    def __init__(
        self, accepted: AcceptedConnection[RpcStreamEndpoint[Any]], limits: Limits
    ) -> None:
        self.accepted = accepted
        self.socket = accepted.socket
        self.connection = accepted.connection
        self.limits = limits
        self.stream = accepted.endpoint.stream
        self.close_event = asyncio.Event()
        self.close_value: tuple[RpcConnectionClose, str] = (
            RpcConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self.connection.set_close_handler(self.request_close)
        self._binary_input = (
            BinaryInput.create(self.limits.max_queue_size)
            if self.stream.has_input
            else None
        )
        self.generator: AsyncGenerator[Any, None] | None = None

    async def run(self) -> None:
        try:
            async with (
                self.accepted.scope(self._stream_values()) as scoped,
                self.stream.resolver_scope(scoped) as stream_resolver,
            ):
                self.arguments = {
                    p.name: await stream_resolver.resolve(p.dependency)
                    for p in self.stream.injected_parameters
                }
                self.arguments.update(self.accepted.path_arguments())
                if self.stream.is_generator:
                    self.generator = self.stream.function(**self.arguments)
                    run = self._write()
                else:
                    run = self._handle()
                tasks = [asyncio.create_task(run), asyncio.create_task(self._read())]
                try:
                    self.connection.track_startup(None)
                    await self.close_event.wait()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    if self.generator is not None:
                        try:
                            await self.generator.aclose()
                        except Exception as error:  # noqa: BLE001 -- generator cleanup must not skip the remaining session cleanup
                            self._close_stream_error(error)
                        self.generator = None
        except asyncio.CancelledError:
            shutdown = self.connection.close_code or RpcConnectionClose.SHUTDOWN
            self.close_value = (shutdown, self.connection.close_reason)
            self.connection.record_close(shutdown, self.connection.close_reason)
            raise
        except Exception as error:  # noqa: BLE001 -- binary stream task failures become a connection close
            self._close_stream_error(error)
        finally:
            if self.generator is not None:
                try:
                    await self.generator.aclose()
                except Exception as error:  # noqa: BLE001 -- generator cleanup must still close the socket
                    self._close_stream_error(error)
            if not self.client_closed:
                with suppress(Disconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def client_disconnected(self, error: Disconnect) -> None:
        self.client_closed = True
        self.request_close(error.code, error.reason, error.raw_close_code)

    def request_close(
        self, code: RpcConnectionClose, reason: str, raw_close_code: int | None = None
    ) -> None:
        request_session_close(self, code, reason, raw_close_code=raw_close_code)

    def _stream_values(self) -> dict[type[Any], object]:
        if self.stream.is_generator:
            return {}
        values: dict[type[Any], object] = {
            BinaryOutput: BinaryOutput.create(
                self.socket, self.connection, self.accepted.activity
            )
        }
        if self._binary_input is not None:
            values[BinaryInput] = self._binary_input
        return values

    async def _write(self) -> None:
        try:
            assert self.generator is not None
            async for frame in self.generator:
                if not isinstance(frame, bytes | bytearray | memoryview):
                    record_error(TypeError("Binary stream yielded a non-bytes value"))
                    logger.error("Binary stream yielded a non-bytes value")
                    self.request_close(
                        RpcConnectionClose.INTERNAL_ERROR, "Internal error"
                    )
                    return
                data = bytes(frame)
                await self.socket.send_bytes(data)
                await self.accepted.notify(
                    "stream_frame_sent", self.connection, len(data)
                )
            self.request_close(RpcConnectionClose.NORMAL, "")
        except asyncio.CancelledError:
            raise
        except Disconnect as error:
            self.client_disconnected(error)
        except Exception as error:  # noqa: BLE001 -- output failures follow the binary stream close policy
            self._close_stream_error(error)

    async def _handle(self) -> None:
        try:
            await self.stream.function(**self.arguments)
            self.request_close(RpcConnectionClose.NORMAL, "")
        except asyncio.CancelledError:
            raise
        except Disconnect as error:
            self.client_disconnected(error)
        except Exception as error:  # noqa: BLE001 -- user stream handlers follow the configured close policy
            self._close_stream_error(error)

    async def _read(self) -> None:
        input_ended = False
        try:
            while True:
                frame = await self.socket.receive()
                if self._binary_input is None:
                    self.request_close(
                        RpcConnectionClose.PROTOCOL_ERROR,
                        "Binary stream is server-to-client",
                    )
                    return
                size = len(frame.encode() if isinstance(frame, str) else frame)
                if (
                    self.limits.max_message_bytes is not None
                    and size > self.limits.max_message_bytes
                ):
                    self.request_close(RpcConnectionClose.MESSAGE_TOO_BIG, "")
                    return
                if isinstance(frame, str):
                    if input_ended or not is_input_end(frame):
                        self.request_close(
                            RpcConnectionClose.PROTOCOL_ERROR,
                            "Unexpected text frame on a binary stream",
                        )
                        return
                    input_ended = True
                    await self._binary_input.end_input()
                elif input_ended:
                    self.request_close(
                        RpcConnectionClose.PROTOCOL_ERROR, "Binary input after end"
                    )
                    return
                else:
                    await self._binary_input.enqueue(frame)
                    await self.accepted.notify(
                        "stream_frame_received", self.connection, len(frame)
                    )
        except Disconnect as error:
            self.client_disconnected(error)
        except Exception as error:  # noqa: BLE001 -- input failures follow the binary stream close policy
            self._close_stream_error(error)

    def _close_stream_error(self, error: Exception) -> None:
        if isinstance(error, RpcStreamClose):
            self.request_close(error.close, error.reason)
            return
        record_error(error)
        rejected = map_rejection(error, self.accepted.options.rejections)
        if rejected is not None:
            self.request_close(REJECTION_CLOSES[rejected.rejection], rejected.reason)
            return
        mapped = self._mapped_error(error)
        if mapped is not None:
            self.request_close(
                RpcConnectionClose.POLICY_VIOLATION, f"{mapped.code}: {mapped.message}"
            )
            return
        logger.error("RPC binary stream failed", exc_info=error)
        self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")

    def _mapped_error(self, error: Exception) -> RpcError | None:
        if isinstance(error, RpcError):
            return error
        error_mapper = self.accepted.options.error_mapper
        if error_mapper is None:
            return None
        try:
            return error_mapper(error)
        except Exception:
            logger.exception("RPC binary stream error mapper failed")
            return None


class SocketSession:
    def __init__(
        self, accepted: AcceptedConnection[RpcSocketEndpoint[Any]], limits: Limits
    ) -> None:
        self.accepted = accepted
        self.socket = accepted.socket
        self.connection = accepted.connection
        self.limits = limits
        self.definition = accepted.endpoint.socket
        self.closes = bind_contracts(self.definition.closes)
        self.close_event = asyncio.Event()
        self.close_value: tuple[RpcConnectionClose, str] = (
            RpcConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self.connection.set_close_handler(self.request_close)
        self._socket_handle = Socket.create(
            self.socket,
            self.connection,
            self.definition.messages,
            protocol=self.definition.protocol,
            message_contract=self.definition.message_contract,
            limits=self.limits,
            activity=self.accepted.activity,
            request_close=self.request_close,
            disconnected=self.client_disconnected,
        )

    async def run(self) -> None:
        try:
            async with (
                self.accepted.scope({Socket: self._socket_handle}) as self.scoped,
                self.definition.resolver_scope(self.scoped)
                if self.definition.message_parameter is None
                else nullcontext(self.scoped) as socket_resolver,
            ):
                self.arguments = (
                    {
                        p.name: await socket_resolver.resolve(p.dependency)
                        for p in self.definition.injected_parameters
                    }
                    if self.definition.message_parameter is None
                    else {}
                )
                self.arguments.update(self.accepted.path_arguments())

                tasks = [
                    asyncio.create_task(self._handle()),
                    asyncio.create_task(self._read()),
                ]
                try:
                    self.connection.track_startup(None)
                    await self.close_event.wait()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            shutdown = self.connection.close_code or RpcConnectionClose.SHUTDOWN
            self.close_value = (shutdown, self.connection.close_reason)
            self.connection.record_close(shutdown, self.connection.close_reason)
            raise
        except Exception as error:  # noqa: BLE001 -- session task failures are mapped before connection cleanup
            self._close_failure(error)
        finally:
            if not self.client_closed:
                with suppress(Disconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def client_disconnected(self, error: Disconnect) -> None:
        if not self.client_closed:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)

    def request_close(
        self, code: RpcConnectionClose, reason: str, raw_close_code: int | None = None
    ) -> None:
        request_session_close(self, code, reason, raw_close_code=raw_close_code)

    async def _handle(self) -> None:
        try:
            if self.definition.message_parameter is None:
                await self.definition.function(**self.arguments)
            else:
                async for frame in self._socket_handle:
                    await self._respond(frame)
            self.request_close(RpcConnectionClose.NORMAL, "")
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 -- user socket handlers follow the declared close bindings
            self._close_failure(error)

    def _close_failure(self, error: Exception) -> None:
        leaves = leaf_exceptions(error)
        failure = next((e for e in leaves if not isinstance(e, Disconnect)), None)
        if failure is None:
            self.request_close(RpcConnectionClose.NORMAL, "")
            return
        record_error(failure)
        rejected = None
        binding = contract_for(failure, self.closes)
        if binding is not None:
            try:
                rejected = binding.reject(failure)
            except Exception:
                logger.exception("RPC socket close binding failed")
        if rejected is None:
            rejected = map_rejection(failure, self.accepted.options.rejections)
        if rejected is not None:
            self.request_close(REJECTION_CLOSES[rejected.rejection], rejected.reason)
            return
        logger.error("RPC socket %s failed", self.definition.name, exc_info=failure)
        self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")

    async def _respond(self, message: object) -> None:
        async with self.definition.resolver_scope(self.scoped) as message_resolver:
            message_arguments = {
                p.name: await message_resolver.resolve(p.dependency)
                for p in self.definition.injected_parameters
            }
            message_arguments.update(self.accepted.path_arguments())
            assert self.definition.message_parameter is not None
            message_arguments[self.definition.message_parameter] = message
            response = await self.definition.function(**message_arguments)
            await self._socket_handle.send(response)

    async def _read(self) -> None:
        try:
            while True:
                message = await self.socket.receive()
                size = len(message.encode() if isinstance(message, str) else message)
                if (
                    self.limits.max_message_bytes is not None
                    and size > self.limits.max_message_bytes
                ):
                    self.request_close(RpcConnectionClose.MESSAGE_TOO_BIG, "")
                    return
                message_type = (
                    MessageType.TEXT if isinstance(message, str) else MessageType.BINARY
                )
                if message_type not in self.definition.messages:
                    self.request_close(
                        RpcConnectionClose.PROTOCOL_ERROR,
                        f"Unsupported {message_type} message",
                    )
                    return
                if not await self._socket_handle.enqueue(message):
                    return
                await self.accepted.notify(
                    "stream_frame_received", self.connection, size
                )
        except Disconnect as error:
            self.client_disconnected(error)
        except Exception as error:
            record_error(error)
            logger.exception("RPC socket reader failed")
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")
