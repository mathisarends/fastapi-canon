import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from time import time
from typing import Annotated, Any

from dishka import DependencyKey, Scope
from fastapi import Depends, HTTPException, WebSocket, WebSocketException
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    solve_dependencies,
)
from fastapi.exceptions import WebSocketRequestValidationError
from starlette.routing import compile_path

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import EXTERNAL_CONTAINER, RouteContext
from fastapi_canon.routing import (
    admission_scope,
    admission_services,
    gate_scope,
    injected_services,
)

from .peer import Peer
from .remote import SignalingPeer
from .signaling import Hello

_OPENING = "fastapi_canon.webrtc.opening"
_HINTS = {
    Scope.SESSION: (
        "Provide the service at APP or SESSION scope or inject a short service scope."
    ),
    Scope.REQUEST: "Provide the service at APP, SESSION or REQUEST scope.",
}


def check_session(
    context: RouteContext,
    factory: Callable[..., object],
    servers: Callable[..., object] | None,
) -> None:
    check = session_check_name(context.feature, context.path)
    if context.external_container:
        context.record(CheckResult(check, "skipped", EXTERNAL_CONTAINER))
        return
    path = context.path
    session = injected_services(get_dependant(path=path, call=factory))
    issues = _missing_services(context, "session", session, scope=Scope.SESSION)
    gates = admission_services(context.dependencies, path=path)
    issues.extend(
        _missing_services(context, "gate or dependency", gates, scope=Scope.REQUEST)
    )
    if servers is not None:
        provider = injected_services(get_dependant(path=path, call=servers))
        issues.extend(
            _missing_services(context, "ICE provider", provider, scope=Scope.REQUEST)
        )
    for issue in issues:
        context.report(issue)
    context.record(CheckResult(check, "failed" if issues else "passed"))


def session_check_name(feature: str, path: str) -> str:
    return f"providers.webrtc:{feature}:{path}"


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


def opening(
    timeout_seconds: float,
) -> Callable[[WebSocket], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def admit(socket: WebSocket) -> AsyncGenerator[None]:
        if _OPENING in socket.scope:
            yield
            return
        deadline = asyncio.timeout(timeout_seconds)
        socket.scope[_OPENING] = deadline
        try:
            async with deadline, admission_scope(socket):
                yield
        except TimeoutError:
            if deadline.expired():
                raise HTTPException(
                    503, "The WebRTC session did not open in time"
                ) from None
            raise
        finally:
            del socket.scope[_OPENING]

    return admit


def negotiation_deadline(socket: WebSocket) -> float:
    opening: asyncio.Timeout = socket.scope[_OPENING]
    connect_by = opening.when()
    assert connect_by is not None
    opening.reschedule(None)
    return connect_by


async def accept_peer(socket: WebSocket, peer: Peer, hello: Hello) -> float | None:
    requested = (hello.offerer, hello.audio, hello.video)
    if (
        isinstance(peer, SignalingPeer)
        and (peer.offerer, peer.audio, peer.video) != requested
    ):
        raise HTTPException(502, "Incompatible upstream WebRTC session")
    expires_at = credential_deadline(socket)
    await socket.accept()
    return expires_at


def credential_deadline(socket: WebSocket) -> float | None:
    expiry = gate_scope(socket).expires_at
    if expiry is None:
        return None
    remaining = expiry - time()
    if remaining <= 0:
        raise WebSocketException(1008, "credentials_expired")
    return asyncio.get_running_loop().time() + remaining


def _missing_services(
    context: RouteContext, owner: str, services: tuple[Any, ...], *, scope: Scope
) -> list[CheckIssue]:
    missing = {
        qualified_name(service)
        for service in services
        if not context.available(DependencyKey(service, ""), scope)
    }
    return [
        CheckIssue(
            "canon.providers.E004",
            f"WebRTC {owner} at {context.path!r} cannot inject {service_name}",
            _HINTS[scope],
            feature_names=(context.feature,),
            locations=(f"WEBSOCKET {context.path}", service_name),
        )
        for service_name in sorted(missing)
    ]
