from __future__ import annotations

import asyncio
import time
from asyncio import timeout_at
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from typing import Any

from fastapi_canon.error import AnyError

from .codec import MessageCodec
from .connection import Connection, Limits
from .dependencies import DependencyResolver
from .dispatch import Dispatcher
from .envelopes import (
    CallFailure,
    CallSuccess,
    RequestEnvelope,
    RequestId,
)
from .errors import (
    CallError,
    InvalidRequestError,
    ParseError,
    RequestCancelledError,
    RequestTimeoutError,
    operation_error,
)
from .middleware import (
    EndpointInfo,
    Middleware,
    RequestContext,
    RequestOutcome,
    RequestScope,
    middleware_scope,
)
from .protocol import (
    MethodDefinition,
    ServiceProtocol,
)
from .request_metadata import (
    observed_request_metadata,
)

type CallResponse = CallSuccess | CallFailure
type ResponseMessage = CallResponse | list[CallResponse] | None

CLIENT_CANCEL = object()


class WebSocketServer:
    _protocol: ServiceProtocol
    _dispatcher: Dispatcher
    _middleware: tuple[Middleware, ...]
    _endpoint: EndpointInfo | None
    _connection: Connection | None
    _codec: MessageCodec
    _limits: Limits
    _semaphore: asyncio.Semaphore
    _methods: dict[str, MethodDefinition]
    _scope_methods: dict[str, MethodDefinition]

    def __init__(self) -> None:
        raise TypeError("WebSocketServer instances are created by Canon")

    @classmethod
    def from_protocol(
        cls,
        protocol: ServiceProtocol,
        *,
        resolver: DependencyResolver | None = None,
        connection: Connection | None = None,
        limits: Limits | None = None,
        middleware: Sequence[Middleware] = (),
        endpoint: EndpointInfo | None = None,
    ) -> WebSocketServer:
        server = cls.__new__(cls)
        server._protocol = protocol
        server._dispatcher = Dispatcher(protocol, resolver=resolver)
        server._middleware = tuple(middleware)
        server._endpoint = endpoint
        server._connection = connection
        server._codec = MessageCodec()
        server._limits = limits if limits is not None else Limits()
        server._semaphore = asyncio.Semaphore(server._limits.max_concurrency)
        server._methods = {method.name: method for method in protocol.methods}
        server._scope_methods = (
            {method.name: method for method in protocol.methods}
            if server._middleware
            else {}
        )
        for subscription in protocol.subscriptions if server._middleware else ():
            for suffix in ("open", "cancel"):
                name = f"{subscription.name}.{suffix}"
                server._scope_methods[name] = MethodDefinition(
                    name=name,
                    handler_name=name,
                    request_name=name,
                    params=subscription.params if suffix == "open" else None,
                    result=Any,
                    raises=subscription.raises,
                )
        return server

    @property
    def protocol(self) -> ServiceProtocol:
        return self._protocol

    @property
    def codec(self) -> MessageCodec:
        return self._codec

    async def handle_json(self, message: str | bytes | bytearray) -> str | None:
        try:
            request = self._codec.decode(message)
        except ParseError as error:
            failure_response = await self.handle_failure(message, error)
            assert failure_response is not None
            return self._codec.encode(failure_response)
        response = await self.handle(request)
        return None if response is None else self._codec.encode(response)

    async def handle(self, raw_request: object) -> ResponseMessage:
        if isinstance(raw_request, list):
            if not raw_request or len(raw_request) > self._limits.max_batch_size:
                return await self.handle_failure(raw_request, InvalidRequestError())
            handling = [self.handle_one_bounded(item) for item in raw_request]
            responses = await asyncio.gather(*handling)
            return [response for response in responses if response is not None] or None
        return await self.handle_one_bounded(raw_request)

    async def handle_one_bounded(
        self,
        raw_request: object,
        *,
        admitted_at: float | None = None,
        envelope: RequestEnvelope | None = None,
    ) -> CallResponse | None:
        async def dispatch(scope: RequestScope | None) -> CallResponse | None:
            return await self._dispatch_request(
                raw_request, scope=scope, envelope=envelope
            )

        return await self.run_bounded(raw_request, dispatch, admitted_at=admitted_at)

    async def run_bounded(  # noqa: C901 -- follows one call from start to end
        self,
        raw_request: object,
        operation: Callable[[RequestScope | None], Awaitable[CallResponse | None]],
        *,
        admitted_at: float | None = None,
    ) -> CallResponse | None:
        timeout = self._request_timeout(raw_request)
        started = (
            asyncio.get_running_loop().time() if admitted_at is None else admitted_at
        )
        deadline = None if timeout is None else started + timeout
        waiting = timeout_at(deadline) if deadline is not None else None

        def interruption(error: BaseException) -> CallError | None:
            if not isinstance(error, asyncio.CancelledError):
                return None
            if waiting is not None and waiting.expired():
                return RequestTimeoutError()
            if not error.args or error.args[0] is not CLIENT_CANCEL:
                return None
            if self._connection is None or self._connection.close_code is None:
                return RequestCancelledError()
            return None

        observed = False
        response: CallResponse | None = None

        def on_error(scope: RequestScope, caught: BaseException) -> None:
            nonlocal observed, response
            if (error := interruption(caught)) is not None:
                response = self._failure_response(raw_request, error, scope=scope)
                observed = True

        failure: CallError | None
        try:
            async with (
                waiting if waiting is not None else nullcontext(),
                (
                    self._request_scope(raw_request, on_error=on_error)
                    if self._middleware
                    else nullcontext(None)
                ) as scope,
                self._semaphore,
            ):
                return await operation(scope)
        except TimeoutError:
            if waiting is None or not waiting.expired():
                raise
            failure = RequestTimeoutError()
        except asyncio.CancelledError as cancelled:
            failure = interruption(cancelled)
            if failure is None:
                raise
        return response if observed else self._failure_response(raw_request, failure)

    async def handle_failure(
        self, raw_request: object, error: Exception
    ) -> CallResponse | None:
        return await self._handle_one(raw_request, failure=error)

    def failure(
        self,
        request_id: RequestId,
        error: Exception,
        *,
        method: str | None = None,
        declared: tuple[AnyError, ...] = (),
    ) -> CallFailure:
        websocket_error = self.map_error(error, method, declared=declared)
        return CallFailure.from_error(request_id, websocket_error)

    def map_error(
        self,
        error: Exception,
        method: str | None = None,
        *,
        declared: tuple[AnyError, ...] = (),
    ) -> CallError:
        return operation_error(
            error,
            method,
            declared=declared,
            registry=self._protocol.error_registry,
        )

    def _request_timeout(self, raw_request: object) -> float | None:
        method = self._methods.get(_request_method(raw_request) or "")
        if method is not None and method.has_timeout:
            return method.timeout_seconds
        return self._limits.request_timeout_seconds

    @asynccontextmanager
    async def _request_scope(
        self,
        raw_request: object,
        *,
        on_error: Callable[[RequestScope, BaseException], None] | None = None,
    ) -> AsyncGenerator[RequestScope, None]:
        request = RequestContext(
            raw_request=raw_request,
            method=_request_method(raw_request),
            request_id=_request_id(raw_request),
            notification=_looks_like_notification(raw_request),
            connection=self._connection,
            metadata=observed_request_metadata(raw_request),
        )
        scope = RequestScope(
            request,
            self._endpoint,
            self._scope_methods.get(request.method or ""),
        )
        started = time.perf_counter()
        caught: BaseException | None = None

        def interrupted(error: BaseException) -> None:
            if on_error is not None:
                on_error(scope, error)
            if scope.outcome is not None:
                scope.outcome = replace(
                    scope.outcome, duration_seconds=time.perf_counter() - started
                )

        async with middleware_scope(
            self._middleware, "request", scope, on_error=interrupted
        ):
            try:
                yield scope
            except BaseException as error:
                caught = error
                raise
            finally:
                previous = scope.outcome
                outcome_error = caught if previous is None else previous.error or caught
                scope.outcome = RequestOutcome(
                    response=None if previous is None else previous.response,
                    duration_seconds=time.perf_counter() - started,
                    error=outcome_error,
                    cancelled=isinstance(caught, asyncio.CancelledError)
                    or (previous is not None and previous.cancelled),
                    code=None if previous is None else previous.code,
                )

    async def _handle_one(
        self, raw_request: object, *, failure: Exception | None = None
    ) -> CallResponse | None:
        if not self._middleware:
            return await self._dispatch_request(raw_request, failure=failure)
        async with self._request_scope(raw_request) as scope:
            return await self._dispatch_request(
                raw_request, failure=failure, scope=scope
            )

    async def _dispatch_request(
        self,
        raw_request: object,
        *,
        failure: Exception | None = None,
        scope: RequestScope | None = None,
        envelope: RequestEnvelope | None = None,
    ) -> CallResponse | None:
        invocation = None
        response: CallResponse | None = None
        try:
            if failure is not None:
                raise failure
            invocation = self._dispatcher.parse_request(raw_request, envelope=envelope)
            result = await self._dispatcher.execute(invocation)
        except Exception as error:  # noqa: BLE001 -- parsing and user handler failures become WebSocket error responses
            return self._failure_response(
                raw_request,
                error,
                scope=scope,
                declared=invocation.method.raises if invocation else (),
            )
        else:
            response = (
                CallSuccess.with_result_annotation(
                    invocation.request.id, result, invocation.method.result
                )
                if invocation.request.expects_response
                else None
            )
            if scope is not None:
                scope.outcome = RequestOutcome(response, 0.0)
        return response

    def _failure_response(
        self,
        raw_request: object,
        error: Exception,
        *,
        scope: RequestScope | None = None,
        declared: tuple[AnyError, ...] = (),
    ) -> CallFailure | None:
        mapped = self.map_error(
            error,
            _request_method(raw_request) if scope is None else scope.request.method,
            declared=declared,
        )
        notification = (
            _looks_like_notification(raw_request)
            if scope is None
            else scope.request.notification
        )
        response = (
            None
            if notification
            else CallFailure.from_error(
                _request_id(raw_request) if scope is None else scope.request.request_id,
                mapped,
            )
        )
        if scope is not None:
            scope.outcome = RequestOutcome(
                response,
                0.0,
                error,
                cancelled=isinstance(error, RequestCancelledError),
                code=mapped.code,
            )
        return response


def _request_id(raw_request: object) -> RequestId:
    if not isinstance(raw_request, dict):
        return None
    request_id = raw_request.get("id")
    if isinstance(request_id, bool):
        return None
    return request_id if isinstance(request_id, str | int) else None


def _request_method(raw_request: object) -> str | None:
    if not isinstance(raw_request, dict):
        return None
    method = raw_request.get("method")
    return method if isinstance(method, str) else None


def _looks_like_notification(raw_request: object) -> bool:
    if not isinstance(raw_request, dict) or "id" in raw_request:
        return False
    return raw_request.get("jsonrpc") == "2.0" and isinstance(
        raw_request.get("method"), str
    )
