from collections.abc import Iterator, Sequence
from functools import partial
from inspect import unwrap

from fastapi import APIRouter
from fastapi.routing import APIRoute
from starlette.routing import WebSocketRoute

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import attached_route
from fastapi_canon.routing import (
    Access,
    AccessDeclaration,
    HttpRouter,
    route_provenance,
)
from fastapi_canon.routing.webrtc_router import WebRTCRouter


def check_access(
    routers: Sequence[APIRouter], issues: list[CheckIssue], checks: list[CheckResult]
) -> None:
    before = len(issues)
    for router in routers:
        for declaration in _operations(router, Access.MISSING, ""):
            if declaration.access in {Access.MISSING, Access.CONFLICT}:
                issues.append(_issue(declaration))
    checks.append(
        CheckResult("routing.access", "failed" if len(issues) > before else "passed")
    )


def _operations(
    router: APIRouter, access: Access, prefix: str
) -> Iterator[AccessDeclaration]:
    if isinstance(router, HttpRouter):
        access = access.then(router.access)
        for operation in router.mcp.operations:
            yield AccessDeclaration(
                operation.label, operation.function, access.then(operation.access)
            )
    if isinstance(router, WebRTCRouter):
        for session in router.sessions:
            yield AccessDeclaration(
                f"WebRTC {session.name} at {prefix}{session.path}",
                session.factory,
                access.then(session.access),
            )
    for route in router.routes:
        child = getattr(route, "original_router", None)
        if isinstance(child, APIRouter):
            context = getattr(route, "include_context", None)
            yield from _operations(
                child, access, prefix + getattr(context, "prefix", "")
            )
        elif isinstance(route, APIRoute) and isinstance(router, HttpRouter):
            yield _http(route, access, prefix)
        elif isinstance(route, WebSocketRoute):
            yield from _websocket(route, access, prefix)


def _http(route: APIRoute, access: Access, prefix: str) -> AccessDeclaration:
    declared = route_provenance(route.openapi_extra)
    source = declared.endpoint if declared else route.endpoint
    name = route.operation_id or route.name
    methods = ", ".join(sorted(route.methods or ()))
    return AccessDeclaration(
        f"{methods} {prefix}{route.path} ({name})",
        source,
        access.then(declared.access) if declared else access,
    )


def _websocket(
    route: WebSocketRoute, access: Access, prefix: str
) -> Iterator[AccessDeclaration]:
    registered = attached_route(route.endpoint)
    handshake = getattr(registered, "handshake", None)
    if isinstance(handshake, AccessDeclaration):
        path = prefix + route.path
        yield AccessDeclaration(
            f"WebSocket handshake {path} ({handshake.name})",
            handshake.source,
            access.then(handshake.access),
        )
        for call in getattr(registered, "calls", ()):
            yield AccessDeclaration(
                f"WebSocket call {call.name} at {path}", call.source, call.access
            )


def _issue(declaration: AccessDeclaration) -> CheckIssue:
    target = unwrap(declaration.source)
    if isinstance(target, partial):
        target = unwrap(target.func)
    location = qualified_name(target)
    code = getattr(target, "__code__", None)
    if code is None:
        code = getattr(type(target).__call__, "__code__", None)
    if code is not None:
        location = f"{location} at {code.co_filename}:{code.co_firstlineno}"
    name = f"{declaration.name} declared by {location}"
    if declaration.access is Access.CONFLICT:
        return CheckIssue(
            "canon.access.E002",
            f"{name} declares public access under a protected router.",
            "Remove requires=public or move the operation out of this router.",
            locations=(location,),
        )
    return CheckIssue(
        "canon.access.E001",
        f"{name} has no access declaration.",
        "Set requires= to a gate or use requires=public for public access.",
        locations=(location,),
    )
