from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from contextvars import ContextVar
from itertools import product
from typing import Any, cast

from pydantic import BaseModel, ValidationError

from fastapi_canon.routing import Resumable, Resume, valid_cursor

from .activity import (
    NotifyActivity,
    notify_activity,
)
from .adapter import adapter
from .codec import MessageCodec
from .dependencies import call_scope
from .dispatch import AdmittedOperation, admit_operation
from .envelopes import (
    CallErrorData,
    CallFailure,
    CallSuccess,
    NotificationEnvelope,
    RequestEnvelope,
)
from .errors import CallError, InvalidParamsError
from .middleware import (
    RequestOutcome,
    RequestScope,
)
from .protocol import SubscriptionDefinition
from .server import CallResponse, WebSocketServer

logger: logging.Logger = logging.getLogger(__name__)


class StreamLimitError(CallError):
    code = "stream_limit"
    title = "Too many message streams"


class SubscriptionSession:
    def __init__(
        self,
        definitions: tuple[SubscriptionDefinition, ...],
        resolver: Any,
        send: Callable[[str], Awaitable[None]],
        *,
        limit: int,
        server: WebSocketServer,
        activity: NotifyActivity | None = None,
    ) -> None:
        self._definitions = {item.name: item for item in definitions}
        self._methods = frozenset(
            f"{name}.{suffix}"
            for name, suffix in product(self._definitions, ("open", "cancel"))
        )
        self._resolver = resolver
        self._send = send
        self._limit = limit
        self._activity = activity
        self._server = server
        self._next_id = 1
        self._tasks: dict[str, tuple[str, asyncio.Task[None]]] = {}
        self._pending_subscriptions = 0
        self._codec = MessageCodec()
        self._request: ContextVar[RequestScope | None] = ContextVar(
            "fastapi_canon.websockets.subscription.request", default=None
        )
        self._responded: ContextVar[bool] = ContextVar(
            "fastapi_canon.websockets.subscription.responded",
            default=False,
        )

    async def wait_finished(self) -> None:
        tasks = [task for _, task in self._tasks.values()]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def handle(
        self, request: RequestEnvelope, *, admitted_at: float | None = None
    ) -> CallResponse | None:
        async def handshake(scope: RequestScope | None) -> None:
            token = self._request.set(scope)
            try:
                await self._handle(request)
            finally:
                self._request.reset(token)

        token = self._responded.set(False)
        try:
            response = await self._server.run_bounded(
                request.model_dump(exclude_unset=True),
                handshake,
                admitted_at=admitted_at,
            )
            return None if self._responded.get() else response
        finally:
            self._responded.reset(token)

    def owns(self, method: str) -> bool:
        return method in self._methods

    async def close(self) -> None:
        tasks = tuple(task for _, task in self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _handle(self, request: RequestEnvelope) -> None:
        if not request.expects_response:
            return
        if isinstance(request.params, list):
            await self._respond(
                request,
                CallFailure.from_error(
                    request.id,
                    InvalidParamsError(message="Message streams require named params"),
                ),
            )
            return
        name = request.method
        if name.endswith(".open"):
            definition = self._definitions[name[: -len(".open")]]
            await self._open(request, definition, request.params)
            return
        requested_id = request.params.get("streamId")
        if isinstance(requested_id, str) and requested_id not in self._tasks:
            await self._respond(request, CallSuccess(id=request.id, result=None))
            return
        if (
            not isinstance(requested_id, str)
            or requested_id not in self._tasks
            or self._tasks[requested_id][0] != name[: -len(".cancel")]
        ):
            await self._respond(
                request,
                CallFailure.from_error(
                    request.id,
                    InvalidParamsError(message="Unknown streamId"),
                ),
            )
            return
        _, task = self._tasks[requested_id]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await self._respond(request, CallSuccess(id=request.id, result=None))

    async def _open(
        self,
        request: RequestEnvelope,
        definition: SubscriptionDefinition,
        raw_params: dict[str, Any],
    ) -> None:
        try:
            if len(self._tasks) + self._pending_subscriptions >= self._limit:
                raise StreamLimitError
            after = None
            if (
                definition.resume_parameter is not None
                and "x-canon-after" in raw_params
            ):
                raw_params = raw_params.copy()
                after = raw_params.pop("x-canon-after")
                if not valid_cursor(after):
                    raise InvalidParamsError(message="Invalid stream cursor")
            omitted = "params" not in request.model_fields_set or (
                after is not None and not raw_params
            )
            params = (
                definition.params_default()
                if definition.params_default is not None and omitted
                else _params(definition, raw_params)
            )
        except CallError as error:
            scope = self._request.get()
            if scope is not None:
                scope.outcome = RequestOutcome(None, 0.0, error)
            await self._respond(request, CallFailure.from_error(request.id, error))
            return
        self._pending_subscriptions += 1
        try:
            admitted = await self._admit(definition, params)
            if isinstance(admitted, CallError):
                await self._respond(
                    request, CallFailure.from_error(request.id, admitted)
                )
                return
            subscription_id = str(self._next_id)
            self._next_id += 1
            await self._respond(
                request,
                CallSuccess(id=request.id, result={"streamId": subscription_id}),
            )
        finally:
            self._pending_subscriptions -= 1
        task = asyncio.create_task(self._run(admitted, subscription_id, after))
        self._tasks[subscription_id] = (definition.name, task)
        task.add_done_callback(lambda _: self._tasks.pop(subscription_id, None))

    async def _admit(
        self, definition: SubscriptionDefinition, params: BaseModel | None
    ) -> AdmittedOperation | CallError:
        try:
            if not definition.gates:
                return await admit_operation(definition, params, self._resolver)
            async with call_scope(self._resolver) as resolver:
                return await admit_operation(definition, params, resolver)
        except Exception as error:  # noqa: BLE001 -- gate and provider failures answer the open request
            mapped = self._server.map_error(
                error, definition.name, declared=definition.raises
            )
            scope = self._request.get()
            if scope is not None:
                scope.outcome = RequestOutcome(None, 0.0, mapped)
            return mapped

    async def _respond(self, request: RequestEnvelope, response: Any) -> None:
        scope = self._request.get()
        if scope is not None:
            scope.outcome = RequestOutcome(
                response,
                0.0,
                error=None if scope.outcome is None else scope.outcome.error,
                code=response.code if isinstance(response, CallFailure) else None,
            )
        if request.expects_response:
            await self._send(self._codec.encode(response))
            self._responded.set(True)

    async def _run(
        self, operation: AdmittedOperation, subscription_id: str, after: str | None
    ) -> None:
        definition = operation.definition
        assert isinstance(definition, SubscriptionDefinition)
        injected = (
            {definition.resume_parameter: Resume(after)}
            if definition.resume_parameter is not None
            else {}
        )
        try:
            async with (
                call_scope(self._resolver) as resolver,
                aclosing(
                    definition.function(
                        **await operation.arguments(resolver), **injected
                    )
                ) as generator,
            ):
                async for payload in generator:
                    metadata = {}
                    if definition.resume_parameter is not None:
                        if not isinstance(payload, Resumable):
                            raise TypeError("Expected Resumable stream item")
                        metadata["cursor"] = payload.cursor
                        payload = payload.data
                    value = adapter(definition.payload).validate_python(payload)
                    message = self._codec.encode(
                        NotificationEnvelope(
                            method=definition.name,
                            params={
                                "streamId": subscription_id,
                                **metadata,
                                "payload": adapter(definition.payload).dump_python(
                                    value, mode="json", by_alias=True
                                ),
                            },
                        )
                    )
                    await self._send_notification(definition.name, message)
            await self._terminal(definition.name, subscription_id, complete=True)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 -- user subscription sources may fail; send a terminal error
            failure = self._server.failure(
                None, error, method=definition.name, declared=definition.raises
            )
            await self._terminal(
                definition.name, subscription_id, complete=False, error=failure.error
            )

    async def _terminal(
        self,
        name: str,
        subscription_id: str,
        *,
        complete: bool,
        error: CallErrorData | None = None,
    ) -> None:
        params: dict[str, Any] = {"streamId": subscription_id, "complete": complete}
        if error is not None:
            params["error"] = error.model_dump(mode="json", exclude_none=True)
        await self._send_notification(
            name,
            self._codec.encode(NotificationEnvelope(method=name, params=params)),
        )

    async def _send_notification(self, name: str, message: str) -> None:
        await self._send(message)
        await notify_activity(
            self._activity, "notification_sent", name, len(message.encode())
        )


def _params(
    definition: SubscriptionDefinition, raw: dict[str, Any]
) -> BaseModel | None:
    if definition.params is None:
        if raw:
            raise InvalidParamsError(message="Message stream takes no params")
        return None
    try:
        validated = adapter(definition.params).validate_python(raw)
        if (
            definition.params_origin is not None
            and type(validated) is not definition.params_origin
        ):
            return definition.params_origin.model_validate(
                validated.model_dump(by_alias=False), by_name=True
            )
        return cast(BaseModel, validated)
    except ValidationError as error:
        raise InvalidParamsError(error, params=raw) from error
