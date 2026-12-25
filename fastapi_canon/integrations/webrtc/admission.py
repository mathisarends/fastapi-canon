import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import time
from typing import Annotated, Any

from dishka import DependencyKey, Scope
from fastapi import Depends, HTTPException, WebSocket, WebSocketException
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    get_parameterless_sub_dependant,
    solve_dependencies,
)
from fastapi.exceptions import WebSocketRequestValidationError
from starlette.routing import compile_path

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import RouteContext
from fastapi_canon.routing import (
    gate_scope,
    injected_resolver_dependency,
)

from .peer import Peer
from .remote import SignalingPeer
from .signaling import Hello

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


@asynccontextmanager
async def opening(timeout_seconds: float) -> AsyncGenerator[float, None]:
    connect_by = asyncio.get_running_loop().time() + timeout_seconds
    deadline = asyncio.timeout_at(connect_by)
    try:
        async with deadline:
            yield connect_by
    except TimeoutError:
        if deadline.expired():
            raise HTTPException(
                503, "The WebRTC session did not open in time"
            ) from None
        raise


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
            "canon.providers.E004",
            f"WebRTC {owner} at {context.path!r} cannot inject {service_name}",
            _HINTS[scope],
            feature_names=(context.feature,),
            locations=(f"WEBSOCKET {context.path}", service_name),
        )
        for service_name in sorted(missing)
    ]
