from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext, suppress
from functools import partial
from typing import Any, NamedTuple

from pydantic import BaseModel, ValidationError

from fastapi_canon.integrations.websockets.activity import (
    NotifyActivity,
    notify_activity,
)
from fastapi_canon.integrations.websockets.adapter import adapter
from fastapi_canon.integrations.websockets.admission import PendingCall, PendingRequests
from fastapi_canon.integrations.websockets.codec import RpcCodec
from fastapi_canon.integrations.websockets.connection import (
    REJECTION_CLOSES,
    STARTUP_EXPIRED,
    RpcBeforeAccept,
    RpcConnection,
    RpcConnectionClose,
    RpcConnectionExpiry,
    RpcDisconnect,
    RpcLimits,
    RpcReject,
    RpcRejection,
    RpcRejections,
    RpcWebSocket,
    rejection_for,
)
from fastapi_canon.integrations.websockets.constants import LOGGER_NAME
from fastapi_canon.integrations.websockets.definition import (
    RpcAnyEndpoint,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
)
from fastapi_canon.integrations.websockets.dependencies import (
    RpcResolver,
    RpcResolverLike,
    as_resolver,
    connection_scope,
    context_values,
)
from fastapi_canon.integrations.websockets.drain import current_drain_session
from fastapi_canon.integrations.websockets.envelopes import (
    RpcFailure,
    RpcNotification,
    RpcRequestEnvelope,
    RpcSuccess,
)
from fastapi_canon.integrations.websockets.errors import (
    RpcError,
    RpcInternalError,
    RpcInvalidRequestError,
    RpcParseError,
    RpcRequestCancelledError,
    RpcServerShuttingDownError,
    bind_contracts,
    contract_for,
    contract_of,
)
from fastapi_canon.integrations.websockets.middleware import (
    RpcMiddlewareLike,
    RpcStreamScope,
    current_serving,
    record_error,
    record_rejection,
    serving_scope,
    stream_scope,
)
from fastapi_canon.integrations.websockets.outgoing import OutgoingQueues
from fastapi_canon.integrations.websockets.protocol import (
    ChannelPathParams,
    RpcEventErrorPolicy,
    RpcNotificationDefinition,
)
from fastapi_canon.integrations.websockets.server import (
    CLIENT_CANCEL,
    RpcErrorMapper,
    RpcServer,
)
from fastapi_canon.integrations.websockets.sockets import RpcMessageType, RpcSocket
from fastapi_canon.integrations.websockets.streams import (
    RpcBinaryInput,
    RpcBinaryOutput,
    RpcInputEndMessage,
    RpcStreamClose,
)
from fastapi_canon.integrations.websockets.subscriptions import SubscriptionSession

logger: logging.Logger = logging.getLogger(LOGGER_NAME)


def map_rejection(
    error: Exception, rejections: RpcRejections | None
) -> RpcReject | None:
    try:
        return rejection_for(error, rejections)
    # User rejection mappers may fail arbitrarily; callers must fall back to an internal
    # error.
    except Exception:
        logger.exception("RPC rejection mapper failed")
        return None


async def serve_endpoint(
    endpoint: RpcEndpoint[Any],
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None = None,
    context: object | Mapping[type[Any], object] | None = None,
    error_mapper: RpcErrorMapper | None = None,
    limits: RpcLimits | None = None,
    before_accept: RpcBeforeAccept | None = None,
    rejections: RpcRejections | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> None:
    async with (
        endpoint.service.drain.session(socket) as session,
        serving_scope(endpoint, socket, middleware) as state,
    ):
        if session is None:
            record_rejection(RpcRejection.UNAVAILABLE)
            return
        await _serve_endpoint(
            endpoint,
            socket,
            resolver=resolver,
            context=context,
            error_mapper=error_mapper,
            limits=limits,
            before_accept=before_accept,
            rejections=rejections,
            activity=None if state is None else state.activity,
            middleware=() if state is None else state.middleware,
        )


class RpcPendingLimitError(RpcError):
    _builtin = True
    code = "pending_limit"
    message = "Too many pending requests"


async def serve_stream_endpoint(
    endpoint: RpcStreamEndpoint[Any],
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None = None,
    context: object | Mapping[type[Any], object] | None = None,
    limits: RpcLimits | None = None,
    before_accept: RpcBeforeAccept | None = None,
    error_mapper: RpcErrorMapper | None = None,
    rejections: RpcRejections | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> None:
    async with (
        endpoint.service.drain.session(socket) as session,
        serving_scope(endpoint, socket, middleware) as state,
    ):
        if session is None:
            record_rejection(RpcRejection.UNAVAILABLE)
            return
        await _serve_stream_endpoint(
            endpoint,
            socket,
            resolver=resolver,
            context=context,
            error_mapper=error_mapper,
            limits=limits,
            before_accept=before_accept,
            rejections=rejections,
            activity=None if state is None else state.activity,
            middleware=() if state is None else state.middleware,
        )


async def serve_socket_endpoint(
    endpoint: RpcSocketEndpoint[Any],
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None = None,
    context: object | Mapping[type[Any], object] | None = None,
    limits: RpcLimits | None = None,
    before_accept: RpcBeforeAccept | None = None,
    rejections: RpcRejections | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> None:
    async with (
        endpoint.service.drain.session(socket) as session,
        serving_scope(endpoint, socket, middleware) as state,
    ):
        if session is None:
            record_rejection(RpcRejection.UNAVAILABLE)
            return
        prepared = await _prepare(
            endpoint,
            socket,
            resolver=resolver,
            context=context,
            path_model=endpoint.socket.path_model,
            before_accept=before_accept,
            rejections=rejections,
        )
        if prepared is None:
            return
        connection, resolved, values, path_values = prepared
        activity = None if state is None else state.activity
        async with _accepted(socket, connection):
            await notify_activity(activity, "connection_opened", connection)
            await _run_socket(
                endpoint,
                socket,
                connection,
                resolved=resolved,
                values=values,
                path_values=path_values,
                limits=limits if limits is not None else RpcLimits(),
                rejections=rejections,
                activity=activity,
            )


async def _serve_endpoint(
    endpoint: RpcEndpoint[Any],
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None = None,
    context: object | Mapping[type[Any], object] | None = None,
    error_mapper: RpcErrorMapper | None = None,
    limits: RpcLimits | None = None,
    before_accept: RpcBeforeAccept | None = None,
    rejections: RpcRejections | None = None,
    activity: NotifyActivity | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> None:
    limits = limits or RpcLimits()
    prepared = await _prepare(
        endpoint,
        socket,
        resolver=resolver,
        context=context,
        path_model=endpoint.path_model,
        before_accept=before_accept,
        rejections=rejections,
    )
    if prepared is None:
        return
    connection, resolved, values, _ = prepared
    async with _accepted(socket, connection):
        await notify_activity(activity, "connection_opened", connection)
        await _run_rpc_endpoint(
            endpoint,
            socket,
            connection,
            resolved=resolved,
            values=values,
            error_mapper=error_mapper,
            limits=limits,
            rejections=rejections,
            activity=activity,
            middleware=middleware,
        )


async def _run_rpc_endpoint(
    endpoint: RpcEndpoint[Any],
    socket: RpcWebSocket,
    connection: RpcConnection,
    *,
    resolved: RpcResolver,
    values: dict[type[Any], object],
    error_mapper: RpcErrorMapper | None,
    limits: RpcLimits,
    rejections: RpcRejections | None,
    activity: NotifyActivity | None,
    middleware: Sequence[RpcMiddlewareLike],
) -> None:
    await _RpcSession(
        endpoint,
        socket,
        connection,
        resolved,
        values,
        error_mapper,
        limits,
        rejections,
        activity,
        middleware,
    ).run()


async def _flush(
    outgoing: OutgoingQueues,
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


class _RpcSession:
    def __init__(
        self,
        endpoint: RpcEndpoint[Any],
        socket: RpcWebSocket,
        connection: RpcConnection,
        resolved: RpcResolver,
        values: dict[type[Any], object],
        error_mapper: RpcErrorMapper | None,
        limits: RpcLimits,
        rejections: RpcRejections | None,
        activity: NotifyActivity | None,
        middleware: Sequence[RpcMiddlewareLike],
    ) -> None:
        self.endpoint = endpoint
        self.socket = socket
        self.connection = connection
        self.resolved = resolved
        self.values = values
        self.error_mapper = error_mapper
        self.limits = limits
        self.rejections = rejections
        self.activity = activity
        self.middleware = middleware
        self.close_event = asyncio.Event()
        self.close_value: tuple[RpcConnectionClose, str] = (
            RpcConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self._outgoing = OutgoingQueues(self.limits.max_queue_size)
        self._slow_consumer_reported = False
        self._pending_rejections = 0
        self.pending = PendingRequests(self.limits.max_pending_requests)
        self._codec = RpcCodec()
        self.connection.set_close_handler(self.request_close)
        self._tasks: set[asyncio.Task[None]] = set()
        self._call_tasks: set[asyncio.Task[RpcSuccess | RpcFailure | None]] = set()
        self.requests: dict[tuple[type[str] | type[int], str | int], PendingCall] = {}

    async def run(self) -> None:
        try:
            async with connection_scope(self.resolved, self.values) as self.scoped:
                self.server = RpcServer.from_channel(
                    self.endpoint.protocol,
                    resolver=self.scoped,
                    error_mapper=self.error_mapper,
                    middleware=self.middleware,
                    endpoint=self.endpoint,
                    connection=self.connection,
                    limits=self.limits,
                    strict_errors=self.endpoint.service.strict_errors,
                )
                self.subscriptions = SubscriptionSession(
                    self.endpoint.protocol.subscriptions,
                    self.scoped,
                    self._send_outgoing,
                    limit=self.limits.max_streams,
                    server=self.server,
                    activity=self.activity,
                )
                self._writer_task = asyncio.create_task(self._writer())
                self._producers = [
                    asyncio.create_task(self._reader()),
                    asyncio.create_task(self._events()),
                ]
                drain_session = current_drain_session()
                if drain_session is not None:
                    drain_session.begin = self._graceful
                    drain_session.ready.set()
                try:
                    self.connection.track_startup(None)
                    await self.close_event.wait()
                    for task in (*self._producers, *self._tasks, *self._call_tasks):
                        task.cancel()
                    await asyncio.gather(
                        *self._producers,
                        *self._tasks,
                        *self._call_tasks,
                        return_exceptions=True,
                    )
                    await self.subscriptions.close()
                    if self.close_value[0] in (
                        RpcConnectionClose.NORMAL,
                        RpcConnectionClose.SHUTDOWN,
                    ):
                        await _flush(
                            self._outgoing,
                            self._writer_task,
                            self.limits.send_timeout_seconds,
                        )
                finally:
                    for task in (
                        self._writer_task,
                        *self._producers,
                        *self._tasks,
                        *self._call_tasks,
                    ):
                        task.cancel()
                    try:
                        await asyncio.gather(
                            self._writer_task,
                            *self._producers,
                            *self._tasks,
                            *self._call_tasks,
                            return_exceptions=True,
                        )
                    finally:
                        await self.subscriptions.close()
        except asyncio.CancelledError:
            shutdown = self.connection.close_code or RpcConnectionClose.SHUTDOWN
            self.close_value = (shutdown, self.connection.close_reason)
            self.connection.record_close(shutdown, self.connection.close_reason)
            if not self.client_closed:
                with suppress(RpcDisconnect):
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
                with suppress(RpcDisconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def request_close(
        self, code: RpcConnectionClose, reason: str, raw_close_code: int | None = None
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
                        await self.socket.send(message.text)
                    if message.event_name is not None and self.activity is not None:
                        await self.activity(
                            "notification_sent",
                            message.event_name,
                            len(message.text.encode()),
                        )
                finally:
                    message.task_done()
        except asyncio.CancelledError:
            raise
        except RpcDisconnect as error:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)
        except TimeoutError as error:
            record_error(error)
            logger.warning("RPC client too slow: socket send blocked")
            self.request_close(RpcConnectionClose.POLICY_VIOLATION, "Client too slow")
            await self._report_slow_consumer()
        # Adapter-specific writer failures must close the connection and release pending
        # work.
        except Exception as error:
            record_error(error)
            logger.exception("RPC writer failed")
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")

    def _invocation_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            record_error(error)
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")

    def _call_done(
        self,
        call: PendingCall,
        key: tuple[type[str] | type[int], str | int] | None,
        task: asyncio.Task[RpcSuccess | RpcFailure | None],
    ) -> None:
        self._call_tasks.discard(call.task)
        if call.reservation is not None:
            self.pending.release(call.reservation)
        if key is not None and self.requests.get(key) is call:
            del self.requests[key]

    async def _reader(self) -> None:
        try:
            while True:
                frame = await self.socket.receive()
                size = len(frame if isinstance(frame, bytes) else frame.encode())
                if (
                    self.limits.max_message_bytes is not None
                    and size > self.limits.max_message_bytes
                ):
                    self.request_close(RpcConnectionClose.MESSAGE_TOO_BIG, "")
                    return
                if isinstance(frame, bytes):
                    try:
                        frame = frame.decode()
                    except UnicodeDecodeError:
                        self.request_close(
                            RpcConnectionClose.PROTOCOL_ERROR, "Invalid RPC frame"
                        )
                        return
                try:
                    message = self._codec.decode(frame)
                except RpcParseError as error:
                    if not self._schedule_failure(frame, error):
                        return
                    continue
                batch = isinstance(message, list)
                if isinstance(message, list) and (
                    not message or len(message) > self.limits.max_batch_size
                ):
                    if not self._schedule_failure(message, RpcInvalidRequestError()):
                        return
                    continue
                items = []
                controls = []
                collectors_full = (
                    len(self._tasks)
                    >= self.limits.max_pending_requests + self.limits.max_queue_size
                )
                for item in message if isinstance(message, list) else [message]:
                    if self._cancel_request(item):
                        continue
                    if isinstance(item, dict) and item.get("method") == "$/ping":
                        valid = (
                            item.get("jsonrpc") == "2.0"
                            and set(item) <= {"jsonrpc", "method", "id", "params"}
                            and (item.get("params", {}) == {})
                            and ("id" not in item or type(item["id"]) in (str, int))
                        )
                        if "id" in item:
                            response = (
                                RpcSuccess(id=item["id"], result=None)
                                if valid
                                else RpcFailure.from_error(
                                    None, RpcInvalidRequestError()
                                )
                            )
                            controls.append(response)
                        continue
                    if collectors_full:
                        self.request_close(
                            RpcConnectionClose.POLICY_VIOLATION,
                            "Too many response collectors",
                        )
                        return
                    try:
                        envelope = RpcRequestEnvelope.model_validate(item)
                        if envelope.method == "$/cancelRequest":
                            raise ValueError("Cancellation must be a notification")
                    except (ValidationError, ValueError):
                        envelope = None
                        invalid = True
                        reservation = None
                    else:
                        invalid = False
                        reservation = (
                            None
                            if self.endpoint.service.drain.draining
                            else self.pending.reserve()
                        )
                    key = None
                    if (
                        not invalid
                        and isinstance(item, dict)
                        and type(item.get("id")) in (str, int)
                    ):
                        key = (type(item["id"]), item["id"])
                        if key in self.requests:
                            if reservation is not None:
                                self.pending.release(reservation)
                            self.request_close(
                                RpcConnectionClose.PROTOCOL_ERROR,
                                "Duplicate in-flight request id",
                            )
                            return
                    call = PendingCall(
                        message=item,
                        reservation=reservation,
                        invalid=invalid,
                        batch=batch,
                        admitted_at=asyncio.get_running_loop().time(),
                        shutting_down=not invalid
                        and self.endpoint.service.drain.draining,
                        envelope=envelope,
                    )
                    call.schedule(self._invoke_one(call))
                    self._call_tasks.add(call.task)
                    if key is not None:
                        self.requests[key] = call
                    call.task.add_done_callback(partial(self._call_done, call, key))
                    items.append(call)
                if not items and (not controls):
                    continue
                if (
                    len(self._tasks)
                    >= self.limits.max_pending_requests + self.limits.max_queue_size
                ):
                    self.request_close(
                        RpcConnectionClose.POLICY_VIOLATION,
                        "Too many response collectors",
                    )
                    return
                task = asyncio.create_task(self._invoke(items, batch, controls))
                self._tasks.add(task)
                task.add_done_callback(self._invocation_done)
        except RpcDisconnect as error:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)
        # Adapter and request-processing failures must close the connection and release
        # pending work.
        except Exception as error:
            record_error(error)
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")

    async def _invoke_one(self, call: PendingCall) -> RpcSuccess | RpcFailure | None:
        call.start()
        message = call.message
        try:
            if call.invalid:
                return await self.server.handle_failure(
                    message, RpcInvalidRequestError()
                )
            if call.shutting_down:
                return await self.server.handle_failure(
                    message, RpcServerShuttingDownError()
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
                self.pending.release(call.reservation)

    async def _invoke(
        self,
        items: Sequence[PendingCall],
        batch: bool,
        controls: Sequence[RpcSuccess | RpcFailure] = (),
    ) -> None:
        try:
            responses = (
                [await self._collect_one(items[0])]
                if len(items) == 1
                else await asyncio.gather(*(self._collect_one(call) for call in items))
            )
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
                self._codec.encode(completed if batch else completed[0])
            )

    async def _send_outgoing(
        self, message: str, *, event: RpcNotificationDefinition | None = None
    ) -> None:
        try:
            async with asyncio.timeout(self.limits.send_timeout_seconds):
                dropped = await self._outgoing.put(message, event)
            if dropped and event is not None:
                await notify_activity(
                    self.activity, "notification_dropped", event.name, 1
                )
                # A synchronous burst from an async generator must yield to the writer.
                await asyncio.sleep(0)
        except TimeoutError:
            logger.warning("RPC client too slow: outgoing queue blocked")
            self.request_close(RpcConnectionClose.POLICY_VIOLATION, "Client too slow")
            await self._report_slow_consumer()

    async def _report_slow_consumer(self) -> None:
        if self._slow_consumer_reported:
            return
        self._slow_consumer_reported = True
        await notify_activity(self.activity, "slow_consumer_closed", self.connection)

    async def _collect_one(self, call: PendingCall) -> RpcSuccess | RpcFailure | None:
        try:
            return await call.task
        except asyncio.CancelledError:
            if (
                call.started
                or not call.cancel_requested
                or self.close_event.is_set()
                or (
                    (current := asyncio.current_task()) is not None
                    and current.cancelling()
                )
            ):
                raise
            return await self.server.handle_failure(
                call.message, RpcRequestCancelledError()
            )

    async def _reject_pending(self, message: object) -> RpcSuccess | RpcFailure | None:
        self._pending_rejections += 1
        if self._pending_rejections == 1:
            logger.warning("RPC client exceeded max_pending_requests")
        return await self.server.handle_failure(message, RpcPendingLimitError())

    def _schedule_failure(self, message: object, error: Exception) -> bool:
        if (
            len(self._tasks)
            >= self.limits.max_pending_requests + self.limits.max_queue_size
        ):
            self.request_close(
                RpcConnectionClose.POLICY_VIOLATION, "Too many response collectors"
            )
            return False

        async def respond() -> None:
            response = await self.server.handle_failure(message, error)
            if response is not None and (not self.close_event.is_set()):
                await self._send_outgoing(self._codec.encode(response))

        task = asyncio.create_task(respond())
        self._tasks.add(task)
        task.add_done_callback(self._invocation_done)
        return True

    def _cancel_request(self, item: object) -> bool:
        if not isinstance(item, dict) or item.get("method") != "$/cancelRequest":
            return False
        if "id" in item:
            return False
        params = item.get("params")
        if (
            item.get("jsonrpc") == "2.0"
            and set(item) == {"jsonrpc", "method", "params"}
            and isinstance(params, dict)
            and (set(params) == {"id"})
            and (type(params["id"]) in (str, int))
        ):
            call = self.requests.get((type(params["id"]), params["id"]))
            if (
                call is not None
                and call.reservation is not None
                and (not call.cancel_requested)
                and (not call.task.done())
            ):
                call.cancel(CLIENT_CANCEL)
        return True

    async def _events(self) -> None:
        sources = [
            asyncio.create_task(
                _event_source(
                    event,
                    self.scoped,
                    partial(self._send_outgoing, event=event),
                    rejections=self.rejections,
                    server=self.server,
                )
            )
            for event in self.endpoint.protocol.notifications
        ]
        try:
            await asyncio.gather(*sources)
        except asyncio.CancelledError:
            raise
        # Application event sources may fail arbitrarily; translate failures into the
        # configured connection close.
        except Exception as error:
            record_error(error)
            rejected = map_rejection(error, self.rejections)
            if rejected is not None:
                self.request_close(
                    REJECTION_CLOSES[rejected.rejection], rejected.reason
                )
                return
            logger.exception("RPC event source failed")
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")
            return
        finally:
            for source in sources:
                source.cancel()
            await asyncio.gather(*sources, return_exceptions=True)
        if self.endpoint.close_when_events_complete:
            self.request_close(RpcConnectionClose.NORMAL, "")

    async def _graceful(self) -> None:
        self._producers[1].cancel()
        await asyncio.gather(self._producers[1], return_exceptions=True)
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        await self.subscriptions.wait_finished()
        self._producers[0].cancel()
        await asyncio.gather(
            self._producers[0], *tuple(self._tasks), return_exceptions=True
        )
        await _flush(self._outgoing, self._writer_task, None)
        self.request_close(RpcConnectionClose.SERVICE_RESTART, "Server restarting")


async def _event_source(
    event: RpcNotificationDefinition,
    resolver: RpcResolver,
    send: Callable[[str], Awaitable[None]],
    *,
    rejections: RpcRejections | None,
    server: RpcServer,
) -> None:
    try:
        arguments = {
            parameter.name: await resolver.resolve(parameter.dependency)
            for parameter in event.injected_parameters
        }
        payload_adapter = adapter(event.payload)
        codec = RpcCodec()
        assert event.function is not None
        async for payload in event.function(**arguments):
            try:
                value = payload_adapter.validate_python(payload)
                message = codec.encode(
                    RpcNotification.with_payload_annotation(
                        event.name, value, event.payload
                    )
                )
            # User event serializers may fail arbitrarily; apply the event declaration's
            # skip-or-close policy.
            except Exception:
                logger.exception("RPC event %s produced an invalid payload", event.name)
                if event.on_error is RpcEventErrorPolicy.CLOSE:
                    raise
                continue
            await send(message)
    except asyncio.CancelledError:
        raise
    # Application event sources may fail arbitrarily; map declared errors before closing
    # the connection.
    except Exception as error:
        binding = contract_for(
            error,
            bind_contracts(
                binding
                for declared in event.raises
                if (binding := contract_of(declared)) is not None
            ),
        )
        if binding is not None:
            try:
                rejected = binding.reject(error)
            except Exception:
                logger.exception("RPC event error binding failed for %s", event.name)
                raise RpcReject(
                    RpcRejection.INTERNAL_ERROR, "Internal error"
                ) from error
            if rejected is not None:
                raise rejected from error
        record_error(error)
        rejected = map_rejection(error, rejections)
        if rejected is not None:
            raise rejected from error
        mapped = server.map_error(error, event.name, declared=event.raises)
        if event.on_error is RpcEventErrorPolicy.CLOSE:
            rejection = (
                RpcRejection.INTERNAL_ERROR
                if isinstance(mapped, RpcInternalError)
                else RpcRejection.FORBIDDEN
            )
            raise RpcReject(rejection, mapped.message) from error


async def _serve_stream_endpoint(
    endpoint: RpcStreamEndpoint[Any],
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None = None,
    context: object | Mapping[type[Any], object] | None = None,
    limits: RpcLimits | None = None,
    before_accept: RpcBeforeAccept | None = None,
    error_mapper: RpcErrorMapper | None = None,
    rejections: RpcRejections | None = None,
    activity: NotifyActivity | None = None,
    middleware: Sequence[RpcMiddlewareLike] = (),
) -> None:
    limits = limits or RpcLimits()
    stream = endpoint.stream
    prepared = await _prepare(
        endpoint,
        socket,
        resolver=resolver,
        context=context,
        path_model=stream.path_model,
        before_accept=before_accept,
        rejections=rejections,
    )
    if prepared is None:
        return
    connection, resolved, values, path_values = prepared
    async with _accepted(socket, connection):
        await notify_activity(activity, "connection_opened", connection)
        async with (
            stream_scope(RpcStreamScope(endpoint, connection), middleware)
            if middleware
            else nullcontext()
        ):
            await _run_stream_endpoint(
                endpoint,
                socket,
                connection,
                resolved=resolved,
                values=values,
                path_values=path_values,
                limits=limits,
                error_mapper=error_mapper,
                rejections=rejections,
                activity=activity,
            )


async def _prepare(
    endpoint: RpcAnyEndpoint,
    socket: RpcWebSocket,
    *,
    resolver: RpcResolverLike | None,
    context: object | Mapping[type[Any], object] | None,
    path_model: type[BaseModel] | None = None,
    before_accept: RpcBeforeAccept | None = None,
    rejections: RpcRejections | None = None,
) -> _Prepared | None:
    endpoint.service.freeze()
    resolved = as_resolver(resolver)
    values = context_values(context)
    path_params = (
        socket.handshake.path_params or endpoint.match(socket.handshake.path) or {}
    )
    connection = RpcConnection.create(endpoint.name, socket, path_params)
    drain_session = current_drain_session()
    if drain_session is not None:
        drain_session.connection = connection
        if not isinstance(endpoint, RpcEndpoint):
            drain_session.ready.set()
    state = current_serving()
    if state is not None:
        state.scope.connection = connection
    base_values = {**values, RpcConnection: connection}
    if (
        endpoint.subprotocol is not None
        and endpoint.subprotocol not in socket.handshake.subprotocols
    ):
        record_rejection(RpcRejection.PROTOCOL_ERROR)
        await socket.reject(RpcRejection.PROTOCOL_ERROR, "Unsupported subprotocol")
        return None
    path_values: dict[str, Any] = {}
    if path_model is not None:
        parsed = None
        if not issubclass(
            path_model, ChannelPathParams
        ) or not path_model.missing_path_inputs(path_params):
            with suppress(ValidationError):
                parsed = path_model.model_validate(dict(path_params))
        if parsed is None:
            record_rejection(RpcRejection.NOT_FOUND)
            await socket.reject(RpcRejection.NOT_FOUND, "Invalid path variable")
            return None
        path_values = {name: getattr(parsed, name) for name in path_model.model_fields}
        base_values[path_model] = parsed
    if before_accept is not None:
        try:
            accepted_values = await before_accept(socket.handshake)
        # User admission hooks may fail arbitrarily; reject the handshake before
        # accepting the socket.
        except Exception as error:
            record_error(error)
            rejected = map_rejection(error, rejections)
            if rejected is None:
                logger.exception("RPC before_accept hook failed")
                rejected = RpcReject(RpcRejection.INTERNAL_ERROR, "Internal error")
            record_rejection(rejected.rejection)
            await socket.reject(
                rejected.rejection, rejected.reason, headers=rejected.headers
            )
            return None
        if accepted_values is not None:
            base_values.update(accepted_values)
    expiry = base_values.get(RpcConnectionExpiry)
    if isinstance(expiry, RpcConnectionExpiry):
        connection.expire_at(expiry.expires_at)
    if endpoint.service.drain.draining:
        record_rejection(RpcRejection.UNAVAILABLE)
        await socket.reject(RpcRejection.UNAVAILABLE, "Server restarting")
        return None
    await socket.accept(endpoint.subprotocol)
    connection.mark_accepted()
    if state is not None:
        state.accepted_at = time.perf_counter()
    return _Prepared(connection, resolved, base_values, path_values)


@asynccontextmanager
async def _accepted(
    socket: RpcWebSocket,
    connection: RpcConnection,
) -> AsyncGenerator[None, None]:
    """Close accepted sockets even when expiry interrupts their initialization."""
    task = asyncio.current_task()
    assert task is not None
    cancelling = task.cancelling()
    connection.track_startup(task)
    try:
        yield
    except asyncio.CancelledError as error:
        if (
            not error.args
            or error.args[0] is not STARTUP_EXPIRED
            or task.cancelling() != cancelling + 1
        ):
            if not connection.closed and connection.close_code is None:
                connection.record_close(RpcConnectionClose.SHUTDOWN)
            raise
        task.uncancel()
    except BaseException as error:
        if not connection.closed and connection.close_code is None:
            connection.record_close(
                RpcConnectionClose.SHUTDOWN
                if isinstance(error, asyncio.CancelledError)
                else RpcConnectionClose.INTERNAL_ERROR
            )
        raise
    finally:
        connection.track_startup(None)
        if not connection.closed:
            with suppress(RpcDisconnect):
                await socket.close(
                    connection.close_code or RpcConnectionClose.NORMAL,
                    connection.close_reason,
                )
            connection.mark_closed()


async def _run_stream_endpoint(
    endpoint: RpcStreamEndpoint[Any],
    socket: RpcWebSocket,
    connection: RpcConnection,
    *,
    resolved: RpcResolver,
    values: dict[type[Any], object],
    path_values: dict[str, Any],
    limits: RpcLimits,
    error_mapper: RpcErrorMapper | None,
    rejections: RpcRejections | None,
    activity: NotifyActivity | None,
) -> None:
    await _StreamSession(
        endpoint,
        socket,
        connection,
        resolved,
        values,
        path_values,
        limits,
        error_mapper,
        rejections,
        activity,
    ).run()


class _StreamSession:
    def __init__(
        self,
        endpoint: RpcStreamEndpoint[Any],
        socket: RpcWebSocket,
        connection: RpcConnection,
        resolved: RpcResolver,
        values: dict[type[Any], object],
        path_values: dict[str, Any],
        limits: RpcLimits,
        error_mapper: RpcErrorMapper | None,
        rejections: RpcRejections | None,
        activity: NotifyActivity | None,
    ) -> None:
        self.endpoint = endpoint
        self.socket = socket
        self.connection = connection
        self.resolved = resolved
        self.values = values
        self.path_values = path_values
        self.limits = limits
        self.error_mapper = error_mapper
        self.rejections = rejections
        self.activity = activity
        self.stream = self.endpoint.stream
        self.close_event = asyncio.Event()
        self.close_value: tuple[RpcConnectionClose, str] = (
            RpcConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self.connection.set_close_handler(self.request_close)
        self._binary_input = (
            RpcBinaryInput.create(self.limits.max_queue_size)
            if self.stream.has_input
            else None
        )
        if not self.stream.is_generator:
            self.values = {
                **self.values,
                RpcBinaryOutput: RpcBinaryOutput.create(
                    self.socket, self.connection, self.activity
                ),
            }
            if self._binary_input is not None:
                self.values[RpcBinaryInput] = self._binary_input
        self.generator: AsyncGenerator[Any, None] | None = None

    async def run(self) -> None:
        try:
            async with (
                connection_scope(self.resolved, self.values) as scoped,
                self.stream.resolver_scope(scoped) as stream_resolver,
            ):
                self.arguments = {
                    p.name: await stream_resolver.resolve(p.dependency)
                    for p in self.stream.injected_parameters
                }
                self.arguments.update(self.path_values)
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
                        # Application generator cleanup can fail; map it without
                        # skipping the remaining session cleanup.
                        except Exception as error:
                            self._close_stream_error(error)
                        self.generator = None
        except asyncio.CancelledError:
            shutdown = self.connection.close_code or RpcConnectionClose.SHUTDOWN
            self.close_value = (shutdown, self.connection.close_reason)
            self.connection.record_close(shutdown, self.connection.close_reason)
            raise
        # Binary stream tasks may fail arbitrarily; translate failures into a connection
        # close.
        except Exception as error:
            self._close_stream_error(error)
        finally:
            if self.generator is not None:
                try:
                    await self.generator.aclose()
                # Application generator cleanup can fail; still close the socket and
                # mark the connection closed.
                except Exception as error:
                    self._close_stream_error(error)
            if not self.client_closed:
                with suppress(RpcDisconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def client_disconnected(self, error: RpcDisconnect) -> None:
        self.client_closed = True
        self.request_close(error.code, error.reason, error.raw_close_code)

    def request_close(
        self, code: RpcConnectionClose, reason: str, raw_close_code: int | None = None
    ) -> None:
        if not self.close_event.is_set() or (
            not self.client_closed
            and self.close_value[0] == RpcConnectionClose.NORMAL
            and (code != RpcConnectionClose.NORMAL)
        ):
            self.close_value = (code, reason)
            self.connection.record_close(code, reason, raw_close_code)
            self.close_event.set()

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
                await notify_activity(
                    self.activity, "stream_frame_sent", self.connection, len(data)
                )
            self.request_close(RpcConnectionClose.NORMAL, "")
        except asyncio.CancelledError:
            raise
        except RpcDisconnect as error:
            self.client_disconnected(error)
        # Adapter and output-generator failures must follow the binary stream close
        # policy.
        except Exception as error:
            self._close_stream_error(error)

    async def _handle(self) -> None:
        try:
            await self.stream.function(**self.arguments)
            self.request_close(RpcConnectionClose.NORMAL, "")
        except asyncio.CancelledError:
            raise
        except RpcDisconnect as error:
            self.client_disconnected(error)
        # User binary stream handlers may fail arbitrarily; apply the configured close
        # policy.
        except Exception as error:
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
                    if input_ended or not _is_input_end(frame):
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
                    await notify_activity(
                        self.activity,
                        "stream_frame_received",
                        self.connection,
                        len(frame),
                    )
        except RpcDisconnect as error:
            self.client_disconnected(error)
        # Adapter and input-processing failures must follow the binary stream close
        # policy.
        except Exception as error:
            self._close_stream_error(error)

    def _close_stream_error(self, error: Exception) -> None:
        if isinstance(error, RpcStreamClose):
            self.request_close(error.close, error.reason)
            return
        record_error(error)
        rejected = map_rejection(error, self.rejections)
        if rejected is not None:
            self.request_close(REJECTION_CLOSES[rejected.rejection], rejected.reason)
            return
        try:
            if isinstance(error, RpcError):
                mapped: RpcError | None = error
            elif self.error_mapper is not None:
                mapped = self.error_mapper(error)
            else:
                mapped = None
        # User error mappers may fail arbitrarily; fall back to the safe internal-error
        # close.
        except Exception:
            logger.exception("RPC binary stream error mapper failed")
            mapped = None
        if mapped is not None:
            self.request_close(
                RpcConnectionClose.POLICY_VIOLATION, f"{mapped.code}: {mapped.message}"
            )
            return
        logger.error("RPC binary stream failed", exc_info=error)
        self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")


def _is_input_end(frame: str) -> bool:
    try:
        RpcInputEndMessage.model_validate_json(frame)
    except ValidationError:
        return False
    return True


async def _run_socket(
    endpoint: RpcSocketEndpoint[Any],
    socket: RpcWebSocket,
    connection: RpcConnection,
    *,
    resolved: RpcResolver,
    values: dict[type[Any], object],
    path_values: dict[str, Any],
    limits: RpcLimits,
    rejections: RpcRejections | None,
    activity: NotifyActivity | None,
) -> None:
    await _SocketSession(
        endpoint,
        socket,
        connection,
        resolved,
        values,
        path_values,
        limits,
        rejections,
        activity,
    ).run()


class _SocketSession:
    def __init__(
        self,
        endpoint: RpcSocketEndpoint[Any],
        socket: RpcWebSocket,
        connection: RpcConnection,
        resolved: RpcResolver,
        values: dict[type[Any], object],
        path_values: dict[str, Any],
        limits: RpcLimits,
        rejections: RpcRejections | None,
        activity: NotifyActivity | None,
    ) -> None:
        self.endpoint = endpoint
        self.socket = socket
        self.connection = connection
        self.resolved = resolved
        self.values = values
        self.path_values = path_values
        self.limits = limits
        self.rejections = rejections
        self.activity = activity
        self.definition = self.endpoint.socket
        self.closes = bind_contracts(self.definition.closes)
        self.close_event = asyncio.Event()
        self.close_value: tuple[RpcConnectionClose, str] = (
            RpcConnectionClose.NORMAL,
            "",
        )
        self.client_closed = False
        self.connection.set_close_handler(self.request_close)
        self._socket_handle = RpcSocket.create(
            self.socket,
            self.connection,
            self.definition.messages,
            protocol=self.definition.protocol,
            message_contract=self.definition.message_contract,
            limits=self.limits,
            activity=self.activity,
            request_close=self.request_close,
            disconnected=self.client_disconnected,
        )
        self.values = {**self.values, RpcSocket: self._socket_handle}

    async def run(self) -> None:
        try:
            async with (
                connection_scope(self.resolved, self.values) as self.scoped,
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
                self.arguments.update(self.path_values)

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
        # Socket session tasks may fail arbitrarily; map their failures before final
        # connection cleanup.
        except Exception as error:
            self._close_failure(error)
        finally:
            if not self.client_closed:
                with suppress(RpcDisconnect):
                    await self.socket.close(*self.close_value)
            self.connection.mark_closed()

    def client_disconnected(self, error: RpcDisconnect) -> None:
        if not self.client_closed:
            self.client_closed = True
            self.request_close(error.code, error.reason, error.raw_close_code)

    def request_close(
        self, code: RpcConnectionClose, reason: str, raw_close_code: int | None = None
    ) -> None:
        if not self.close_event.is_set() or (
            not self.client_closed
            and self.close_value[0] == RpcConnectionClose.NORMAL
            and (code != RpcConnectionClose.NORMAL)
        ):
            self.close_value = (code, reason)
            self.connection.record_close(code, reason, raw_close_code)
            self.close_event.set()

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
        # User socket handlers may fail arbitrarily; apply declared close bindings and
        # rejection mapping.
        except Exception as error:
            self._close_failure(error)

    def _close_failure(self, error: Exception) -> None:
        leaves = _leaf_exceptions(error)
        failure = next((e for e in leaves if not isinstance(e, RpcDisconnect)), None)
        if failure is None:
            self.request_close(RpcConnectionClose.NORMAL, "")
            return
        record_error(failure)
        rejected = None
        binding = contract_for(failure, self.closes)
        if binding is not None:
            try:
                rejected = binding.reject(failure)
            # User close bindings may fail arbitrarily; retain fallback rejection
            # mapping.
            except Exception:
                logger.exception("RPC socket close binding failed")
        if rejected is None:
            rejected = map_rejection(failure, self.rejections)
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
            message_arguments.update(self.path_values)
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
                    RpcMessageType.TEXT
                    if isinstance(message, str)
                    else RpcMessageType.BINARY
                )
                if message_type not in self.definition.messages:
                    self.request_close(
                        RpcConnectionClose.PROTOCOL_ERROR,
                        f"Unsupported {message_type} message",
                    )
                    return
                if not await self._socket_handle.enqueue(message):
                    return
                await notify_activity(
                    self.activity, "stream_frame_received", self.connection, size
                )
        except RpcDisconnect as error:
            self.client_disconnected(error)
        # Adapter-specific receive failures must close the connection and release
        # pending work.
        except Exception as error:
            record_error(error)
            logger.exception("RPC socket reader failed")
            self.request_close(RpcConnectionClose.INTERNAL_ERROR, "Internal error")


def _leaf_exceptions(error: Exception) -> list[Exception]:
    if isinstance(error, ExceptionGroup):
        return [leaf for item in error.exceptions for leaf in _leaf_exceptions(item)]
    return [error]


class _Prepared(NamedTuple):
    connection: RpcConnection
    resolver: RpcResolver
    values: dict[type[Any], object]
    path_values: dict[str, Any]
