import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from time import time
from typing import Annotated, Any

from dishka import AsyncContainer, DependencyKey, Scope
from fastapi import Depends, WebSocket, WebSocketException
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (
    get_dependant,
    get_parameterless_sub_dependant,
    solve_dependencies,
)
from fastapi.exceptions import WebSocketRequestValidationError
from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.routing import compile_path
from starlette.websockets import WebSocketState

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.error import AnyError, ErrorCatalog, ErrorRegistry
from fastapi_canon.integration import RouteContext
from fastapi_canon.routing.injection import (
    ADMISSION,
    Admission,
    VerifiedIdentities,
    bind_identities,
    identity_scope,
    injected_resolver_dependency,
)

_HINTS = {
    Scope.SESSION: "Provide the service at APP or SESSION scope or inject a short service scope.",
    Scope.REQUEST: "Provide the service at APP, SESSION or REQUEST scope.",
}


def check_session(
    context: RouteContext,
    factory: Callable[..., object],
    servers: Callable[..., object] | None,
) -> None:
    check = f"webrtc.session_dependencies:{context.feature}:{context.path}"
    if context.external_container:
        context.record(CheckResult(check, "skipped"))
        return
    path = context.path
    generator = get_dependant(path=path, call=factory)
    issues = _missing_services(context, "session", generator, scope=Scope.SESSION)
    for dependency in context.dependencies:
        gate = get_parameterless_sub_dependant(depends=dependency, path=path)
        issues.extend(
            _missing_services(context, "gate or dependency", gate, scope=Scope.REQUEST)
        )
    if servers is not None:
        provider = get_dependant(path=path, call=servers)
        issues.extend(
            _missing_services(context, "ICE provider", provider, scope=Scope.REQUEST)
        )
    for issue in dict.fromkeys(issues):
        context.report(issue)
    context.record(CheckResult(check, "failed" if issues else "passed"))


def admission(errors: ErrorCatalog) -> Callable[[WebSocket], AsyncIterator[None]]:
    async def prepare(socket: WebSocket) -> AsyncIterator[None]:
        async with _admission_scope(socket, errors):
            yield

    return prepare


@asynccontextmanager
async def router_admission(
    socket: WebSocket, errors: Sequence[AnyError]
) -> AsyncGenerator[None]:
    async with _admission_scope(socket, ErrorRegistry(errors=errors)):
        yield


def resolver_after_gates(
    path: str, dependency: Callable[..., object]
) -> Callable[[WebSocket], Awaitable[Any]]:
    def result(value: Annotated[Any, Depends(dependency)]) -> Any:
        return value

    _, path_format, _ = compile_path(path)
    dependant = get_dependant(path=path_format, call=result)

    async def resolve(socket: WebSocket) -> Any:
        solved = await solve_dependencies(
            request=socket,
            dependant=dependant,
            dependency_overrides_provider=socket.app,
            async_exit_stack=socket.scope["fastapi_inner_astack"],
            embed_body_fields=False,
        )
        if solved.errors:
            raise WebSocketRequestValidationError(solved.errors)
        return result(**solved.values)

    return resolve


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


def _missing_services(
    context: RouteContext, owner: str, dependant: Dependant, *, scope: Scope
) -> list[CheckIssue]:
    pending = [dependant]
    missing: set[str] = set()
    while pending:
        current = pending.pop()
        pending.extend(current.dependencies)
        service = injected_resolver_dependency(current.call)
        if service is not None and not context.available(
            DependencyKey(service, ""), scope
        ):
            missing.add(qualified_name(service))
    return [
        CheckIssue(
            "canon.providers.E002",
            f"WebRTC {owner} at {context.path!r} cannot inject {service_name}",
            _HINTS[scope],
            feature_names=(context.feature,),
            locations=(f"WEBSOCKET {context.path}", service_name),
        )
        for service_name in sorted(missing)
    ]


@asynccontextmanager
async def _admission_scope(
    socket: WebSocket, errors: ErrorCatalog
) -> AsyncGenerator[None]:
    try:
        if ADMISSION in socket.scope:
            yield
            return
        async with AsyncExitStack() as stack:
            await _prepare_scope(socket, stack)
            try:
                yield
            finally:
                socket.scope.pop(ADMISSION, None)
    except Exception as error:
        rejection = errors.resolve(error)
        if (
            rejection is None
            or socket.application_state is not WebSocketState.CONNECTING
        ):
            raise
        if "websocket.http.response" in socket.scope.get("extensions", {}):
            await socket.send_denial_response(Response(status_code=rejection.status))
        else:
            await socket.close(1008)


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
