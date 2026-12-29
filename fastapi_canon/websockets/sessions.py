from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from contextlib import suppress
from functools import partial
from typing import Any, TypeGuard

from pydantic import BaseModel, ValidationError

from .admission import PendingCall, PendingRequests
from .connection import ConnectionClose, Disconnect, Limits
from .constants import LOGGER_NAME
from .endpoints import MethodEndpoint
from .envelopes import CallFailure, CallSuccess, RequestEnvelope
from .errors import (
    CallError,
    InvalidRequestError,
    ParseError,
    RequestCancelledError,
    ServerShuttingDownError,
)
from .handshakes import AcceptedConnection
from .middleware import record_error
from .server import CLIENT_CANCEL, WebSocketServer
from .subscriptions import SubscriptionSession

logger: logging.Logger = logging.getLogger(LOGGER_NAME)

type _RequestKey = tuple[type[str] | type[int], str | int]


class PendingLimitError(CallError):
    code = "pending_limit"
    title = "Too many pending requests"


async def flush(
    outgoing: asyncio.Queue[str],
    writer: asyncio.Task[None],
    timeout_seconds: float | None,
) -> None:
    drained = asyncio.create_task(outgoing.join())
    try:
        await asyncio.wait(
            (drained, writer),
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        drained.cancel()


def is_ping(item: object) -> TypeGuard[dict[str, Any]]:
    return isinstance(item, dict) and item.get("method") == "$/ping"


def ping_response(item: dict[str, Any]) -> CallSuccess | CallFailure | None:
    valid = (
        item.get("jsonrpc") == "2.0"
        and set(item) <= {"jsonrpc", "method", "id", "params"}
        and (item.get("params", {}) == {})
        and ("id" not in item or type(item["id"]) in (str, int))
    )
    if "id" not in item:
        return None
    if valid:
        return CallSuccess(id=item["id"], result=None)
    return CallFailure.from_error(None, InvalidRequestError())


def request_envelope(item: object) -> RequestEnvelope | None:
    try:
        envelope = RequestEnvelope.model_validate(item)
    except ValidationError:
        return None
    return None if envelope.method == "$/cancelRequest" else envelope


class CallSession:
    def __init__(
        self, accepted: AcceptedConnection[MethodEndpoint], limits: Limits
    ) -> None:
        self.accepted = accepted
        self.endpoint = accepted.endpoint
        self.socket = accepted.socket
        self.connection = accepted.connection
        self.limits = limits
        self.close_event = asyncio.Event()
        self.close_value: tuple[ConnectionClose, str] = (
            ConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self._outgoing: asyncio.Queue[str] = asyncio.Queue(self.limits.max_queue_size)
        self._slow_consumer_reported = False
        self._pending_rejections = 0
        self._pending = PendingRequests(self.limits.max_pending_requests)
        self.connection.set_close_handler(self.request_close)
        self._tasks: set[asyncio.Task[None]] = set()
        self._call_tasks: set[asyncio.Task[CallSuccess | CallFailure | None]] = set()
        self.requests: dict[_RequestKey, PendingCall] = {}

    async def run(self) -> None:
        try:
            async with self.accepted.scope() as self.scoped:
                self.server = WebSocketServer.from_protocol(
                    self.accepted.endpoint.protocol,
                    resolver=self.scoped,
                    middleware=self.accepted.middleware,
                    endpoint=self.accepted.endpoint,
                    connection=self.connection,
                    limits=self.limits,
                )
                self.codec = self.server.codec
                self.subscriptions = SubscriptionSession(
                    self.accepted.endpoint.protocol.subscriptions,
                    self.scoped,
                    self._send_outgoing,
                    limit=self.limits.max_streams,
                    server=self.server,
                    activity=self.accepted.activity,
                )
                self._writer_task = asyncio.create_task(self._writer())
                self._reader_task = asyncio.create_task(self._reader())
                self.accepted.ready_to_drain(self._graceful)
                try:
                    self.connection.track_startup(None)
                    await self.close_event.wait()
                    for task in (self._reader_task, *self._tasks, *self._call_tasks):
                        task.cancel()
                    await asyncio.gather(
                        self._reader_task,
                        *self._tasks,
                        *self._call_tasks,
                        return_exceptions=True,
                    )
                    await self.subscriptions.close()
                    if self.close_value[0] in (
                        ConnectionClose.NORMAL,
                        ConnectionClose.SHUTDOWN,
                    ):
                        await flush(
                            self._outgoing,
                            self._writer_task,
                            self.limits.send_timeout_seconds,
                        )
                finally:
                    for task in (
                        self._writer_task,
                        self._reader_task,
                        *self._tasks,
                        *self._call_tasks,
                    ):
                        task.cancel()
                    try:
                        await asyncio.gather(
                            self._writer_task,
                            self._reader_task,
                            *self._tasks,
                            *self._call_tasks,
                            return_exceptions=True,
                        )
                    finally:
                        await self.subscriptions.close()
        except asyncio.CancelledError:
            shutdown = self.connection.close_code or ConnectionClose.SHUTDOWN
            self.close_value = (shutdown, self.connection.close_reason)
            self.connection.record_close(shutdown, self.connection.close_reason)
            if not self.client_closed:
                with suppress(Disconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()
            raise
        finally:
            if self._pending_rejections:
                logger.debug(
                    "Rejected %d messages exceeding max_pending_requests "
                    "on this connection",
                    self._pending_rejections,
                )
            if not self.client_closed and (not self.connection.closed):
                with suppress(Disconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def request_close(
        self, code: ConnectionClose, reason: str, raw_close_code: int | None = None
    ) -> None:
        if not self.close_event.is_set():
            self.close_value = (code, reason)
            self.connection.record_close(code, reason, raw_close_code)
            self.close_event.set()

    async def _writer(self) -> None:
        try:
            while True:
                message = await self._outgoing.get()
                try:
                    async with asyncio.timeout(self.limits.send_timeout_seconds):
                        await self.socket.send(message)
                finally:
                    self._outgoing.task_done()
        except asyncio.CancelledError:
            raise
        except Disconnect as error:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)
        except TimeoutError as error:
            record_error(error)
            logger.warning("WebSocket client too slow: socket send blocked")
            self.request_close(ConnectionClose.POLICY_VIOLATION, "Client too slow")
            await self._report_slow_consumer()
        except Exception as error:
            record_error(error)
            logger.exception("WebSocket writer failed")
            self.request_close(ConnectionClose.INTERNAL_ERROR, "internal_error")

    def _invocation_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            record_error(error)
            logger.error("WebSocket response failed", exc_info=error)
            self.request_close(ConnectionClose.INTERNAL_ERROR, "internal_error")

    def _call_done(
        self,
        call: PendingCall,
        key: _RequestKey | None,
        _task: asyncio.Task[CallSuccess | CallFailure | None],
    ) -> None:
        self._call_tasks.discard(call.task)
        if call.reservation is not None:
            self._pending.release(call.reservation)
        if key is not None and self.requests.get(key) is call:
            del self.requests[key]

    async def _reader(self) -> None:
        try:
            while True:
                frame = await self.socket.receive()
                if not await self._read_frame(frame):
                    return
        except Disconnect as error:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)
        except Exception as error:
            record_error(error)
            logger.exception("WebSocket reader failed")
            self.request_close(ConnectionClose.INTERNAL_ERROR, "internal_error")

    async def _read_frame(self, frame: str | bytes) -> bool:
        size = len(frame if isinstance(frame, bytes) else frame.encode())
        if (
            self.limits.max_message_bytes is not None
            and size > self.limits.max_message_bytes
        ):
            self.request_close(ConnectionClose.MESSAGE_TOO_BIG, "")
            return False
        if isinstance(frame, bytes):
            try:
                frame = frame.decode()
            except UnicodeDecodeError:
                self.request_close(
                    ConnectionClose.PROTOCOL_ERROR, "Invalid WebSocket frame"
                )
                return False
        try:
            message = self.codec.decode(frame)
        except ParseError as error:
            return self._schedule_failure(frame, error)
        if isinstance(message, list) and (
            not message or len(message) > self.limits.max_batch_size
        ):
            return self._schedule_failure(message, InvalidRequestError())
        return self._admit(message)

    def _admit(self, message: object) -> bool:
        batch = isinstance(message, list)
        items: list[PendingCall] = []
        controls: list[CallSuccess | CallFailure] = []
        collectors_full = self._collectors_full()
        for item in message if isinstance(message, list) else [message]:
            if self._cancel_request(item):
                continue
            if is_ping(item):
                response = ping_response(item)
                if response is not None:
                    controls.append(response)
                continue
            if collectors_full:
                self._close_full_collectors()
                return False
            call = self._schedule_call(item, batch=batch)
            if call is None:
                return False
            items.append(call)
        if not items and not controls:
            return True
        if self._collectors_full():
            self._close_full_collectors()
            return False
        task = asyncio.create_task(self._invoke(items, controls, batch=batch))
        self._tasks.add(task)
        task.add_done_callback(self._invocation_done)
        return True

    def _schedule_failure(self, message: object, error: Exception) -> bool:
        if self._collectors_full():
            self._close_full_collectors()
            return False

        async def respond() -> None:
            response = await self.server.handle_failure(message, error)
            if response is not None and (not self.close_event.is_set()):
                await self._send_outgoing(self.codec.encode(response))

        task = asyncio.create_task(respond())
        self._tasks.add(task)
        task.add_done_callback(self._invocation_done)
        return True

    def _collectors_full(self) -> bool:
        return (
            len(self._tasks)
            >= self.limits.max_pending_requests + self.limits.max_queue_size
        )

    def _close_full_collectors(self) -> None:
        self.request_close(
            ConnectionClose.POLICY_VIOLATION, "Too many response collectors"
        )

    def _schedule_call(self, item: Any, *, batch: bool) -> PendingCall | None:
        envelope = request_envelope(item)
        invalid = envelope is None
        draining = self.accepted.drain.draining
        reservation = None if invalid or draining else self._pending.reserve()
        key = (
            (type(item["id"]), item["id"])
            if not invalid
            and isinstance(item, dict)
            and type(item.get("id")) in (str, int)
            else None
        )
        if key is not None and key in self.requests:
            if reservation is not None:
                self._pending.release(reservation)
            self.request_close(
                ConnectionClose.PROTOCOL_ERROR,
                "Duplicate in-flight request id",
            )
            return None
        call = PendingCall(
            message=item,
            reservation=reservation,
            invalid=invalid,
            batch=batch,
            admitted_at=asyncio.get_running_loop().time(),
            shutting_down=not invalid and draining,
            envelope=envelope,
        )
        call.schedule(self._invoke_one(call))
        self._call_tasks.add(call.task)
        if key is not None:
            self.requests[key] = call
        call.task.add_done_callback(partial(self._call_done, call, key))
        return call

    async def _invoke_one(self, call: PendingCall) -> CallSuccess | CallFailure | None:
        call.start()
        message = call.message
        try:
            if call.invalid:
                return await self.server.handle_failure(message, InvalidRequestError())
            if call.shutting_down:
                return await self.server.handle_failure(
                    message, ServerShuttingDownError()
                )
            if call.reservation is None:
                return await self._reject_pending(message)
            if not call.batch and self.subscriptions.owns(message["method"]):
                assert call.envelope is not None
                return await self.subscriptions.handle(
                    call.envelope, admitted_at=call.admitted_at
                )
            return await self.server.handle_one_bounded(
                message, admitted_at=call.admitted_at, envelope=call.envelope
            )
        finally:
            if call.reservation is not None:
                self._pending.release(call.reservation)

    async def _invoke(
        self,
        items: Sequence[PendingCall],
        controls: Sequence[CallSuccess | CallFailure] = (),
        *,
        batch: bool,
    ) -> None:
        try:
            if len(items) == 1:
                responses = [await self._collect_one(items[0])]
            else:
                collecting = [self._collect_one(call) for call in items]
                responses = await asyncio.gather(*collecting)
        finally:
            unfinished = [call.task for call in items if not call.task.done()]
            for task in unfinished:
                task.cancel()
            if unfinished:
                await asyncio.gather(*unfinished, return_exceptions=True)
        completed: list[BaseModel] = [
            *controls,
            *(r for r in responses if r is not None),
        ]
        if completed and (not self.close_event.is_set()):
            await self._send_outgoing(
                self.codec.encode(completed if batch else completed[0])
            )

    async def _send_outgoing(self, message: str) -> None:
        try:
            async with asyncio.timeout(self.limits.send_timeout_seconds):
                await self._outgoing.put(message)
        except TimeoutError:
            logger.warning("WebSocket client too slow: outgoing queue blocked")
            self.request_close(ConnectionClose.POLICY_VIOLATION, "Client too slow")
            await self._report_slow_consumer()

    async def _report_slow_consumer(self) -> None:
        if self._slow_consumer_reported:
            return
        self._slow_consumer_reported = True
        await self.accepted.notify("slow_consumer_closed", self.connection)

    async def _collect_one(self, call: PendingCall) -> CallSuccess | CallFailure | None:
        try:
            return await call.task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            cancelling = current is not None and current.cancelling()
            if cancelling or self.close_event.is_set():
                raise
            if call.started or not call.cancel_requested:
                raise
            return await self.server.handle_failure(
                call.message, RequestCancelledError()
            )

    async def _reject_pending(
        self, message: object
    ) -> CallSuccess | CallFailure | None:
        self._pending_rejections += 1
        if self._pending_rejections == 1:
            logger.warning("WebSocket client exceeded max_pending_requests")
        return await self.server.handle_failure(message, PendingLimitError())

    def _cancel_request(self, item: object) -> bool:
        if not isinstance(item, dict) or item.get("method") != "$/cancelRequest":
            return False
        if "id" in item:
            return False
        request_id = _cancelled_request_id(item)
        if request_id is None:
            return True
        call = self.requests.get((type(request_id), request_id))
        if call is None or call.reservation is None:
            return True
        if not call.cancel_requested and not call.task.done():
            call.cancel(CLIENT_CANCEL)
        return True

    async def _graceful(self) -> None:
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        await self.subscriptions.wait_finished()
        self._reader_task.cancel()
        await asyncio.gather(
            self._reader_task, *tuple(self._tasks), return_exceptions=True
        )
        await flush(self._outgoing, self._writer_task, None)
        self.request_close(ConnectionClose.SERVICE_RESTART, "Server restarting")


def _cancelled_request_id(item: Mapping[str, object]) -> str | int | None:
    params = item.get("params")
    if not isinstance(params, dict) or set(params) != {"id"}:
        return None
    if item.get("jsonrpc") != "2.0" or set(item) != {"jsonrpc", "method", "params"}:
        return None
    request_id = params["id"]
    return request_id if type(request_id) in (str, int) else None
