import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from time import time
from typing import Any

from dishka import AsyncContainer, DependencyKey, Scope
from fastapi import WebSocket, WebSocketException
from fastapi.dependencies.utils import get_dependant
from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.websockets import WebSocketState

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.error import ErrorCatalog
from fastapi_canon.integration import RouteContext
from fastapi_canon.routing.injection import (
    ADMISSION,
    Admission,
    VerifiedIdentities,
    bind_identities,
    identity_scope,
    injected_resolver_dependency,
)


def check_factory(context: RouteContext, factory: Callable[..., object]) -> None:
    check = f"webrtc.session_dependencies:{context.feature}:{context.path}"
    if context.external_container:
        context.record(CheckResult(check, "skipped"))
        return
    pending = [get_dependant(path=context.path, call=factory)]
    missing: set[str] = set()
    while pending:
        root = pending.pop()
        pending.extend(root.dependencies)
        service = injected_resolver_dependency(root.call)
        if service is not None and not context.available(
            DependencyKey(service, ""), Scope.SESSION
        ):
            missing.add(qualified_name(service))
    for service_name in sorted(missing):
        context.report(
            CheckIssue(
                "canon.providers.E002",
                f"WebRTC session {context.path!r} cannot inject {service_name}",
                "Provide the service at APP or SESSION scope or inject a short service scope.",
                feature_names=(context.feature,),
                locations=(f"WEBSOCKET {context.path}", service_name),
            )
        )
    context.record(CheckResult(check, "failed" if missing else "passed"))


def admission(errors: ErrorCatalog) -> Callable[[WebSocket], AsyncIterator[None]]:
    async def prepare(socket: WebSocket) -> AsyncIterator[None]:
        try:
            async with AsyncExitStack() as stack:
                await _prepare_scope(socket, stack)
                yield
        except Exception as error:
            rejection = errors.resolve(error)
            if (
                rejection is None
                or socket.application_state is not WebSocketState.CONNECTING
            ):
                raise
            if "websocket.http.response" in socket.scope.get("extensions", {}):
                await socket.send_denial_response(
                    Response(status_code=rejection.status)
                )
            else:
                await socket.close(1008)
        finally:
            socket.scope.pop(ADMISSION, None)

    return prepare


async def finish_admission(socket: WebSocket) -> None:
    scope: Admission = socket.scope[ADMISSION]
    await scope.finish()
    credential_deadline(socket)


def credential_deadline(socket: WebSocket) -> float | None:
    expiry = identity_scope(socket).expires_at
    if expiry is None:
        return None
    remaining = expiry - time()
    if remaining <= 0:
        raise WebSocketException(1008, "credentials_expired")
    return asyncio.get_running_loop().time() + remaining


async def _prepare_scope(socket: WebSocket, stack: AsyncExitStack) -> None:
    identities = identity_scope(socket)
    session: AsyncContainer | None = getattr(socket.state, "dishka_container", None)
    if session is not None:
        request = await stack.enter_async_context(
            session(
                {
                    WebSocket: socket,
                    HTTPConnection: socket,
                    VerifiedIdentities: identities,
                },
                scope=Scope.REQUEST,
            )
        )
        socket.state.dishka_container = request
        stack.callback(setattr, socket.state, "dishka_container", session)

    async def resolve(dependency: type) -> Any:
        container: AsyncContainer = socket.state.dishka_container
        value: Any = await container.get(dependency)
        return bind_identities(value, identities)

    socket.scope[ADMISSION] = Admission(resolve, stack, identities)
