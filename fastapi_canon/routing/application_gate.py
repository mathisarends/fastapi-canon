from __future__ import annotations

from copy import copy
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter
from fastapi.routing import APIRoute
from starlette.routing import WebSocketRoute

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import included_router, reincluded

from .api_router import Router
from .gates import Gate, Requirements, declares_access, gate_steps
from .http import HttpRouter
from .steps import GateStep
from .webrtc_router import WebRTCRouter

if TYPE_CHECKING:
    from fastapi_canon.integrations.webrtc.declarations import Session

_TAKEN = "__canon_application_gate__"
_DECLARED = "__canon_declared_router__"


class ApplicationGate:
    def __init__(self, requires: Requirements) -> None:
        self.requires = requires if isinstance(requires, Gate) else tuple(requires)
        self.steps: tuple[GateStep, ...] = gate_steps(self.requires)
        self._inherited = Router(requires=self.requires)

    def protect(self, router: APIRouter) -> APIRouter:
        if not self.steps or (isinstance(router, HttpRouter) and router.gate_steps):
            return router
        routes = [self._route(route) for route in router.routes]
        protected = copy(router)
        unchanged = all(
            new is old for new, old in zip(routes, router.routes, strict=True)
        )
        if isinstance(protected, HttpRouter):
            unchanged = not protected.default_mcp_gate(self.steps) and unchanged
        if isinstance(protected, WebRTCRouter):
            unchanged = not protected.default_session_gate(self._session) and unchanged
        if unchanged:
            return router
        protected.__dict__[_DECLARED] = declared_router(router)
        protected.routes = routes
        return protected

    def _route(self, route: Any) -> Any:
        child = included_router(route)
        if child is not None:
            if declares_access(route.include_context.dependencies):
                return route
            protected = self.protect(child)
            return route if protected is child else reincluded(route, protected)
        if declares_access(getattr(route, "dependencies", ())):
            return route
        _require_gated_route(route)
        protected = copy(route)
        protected.__dict__[_TAKEN] = True
        protected.dependencies = [*self._inherited.dependencies, *route.dependencies]
        if isinstance(route, APIRoute):
            protected.callbacks = [
                *self._inherited.callbacks,
                *(route.callbacks or ()),
            ]
        return protected

    def _session(self, session: Session) -> Session:
        if declares_access(session.dependencies):
            return session
        return session.inherit(
            "", self._inherited.gate_dependencies, self._inherited.gate_errors
        )


def declared_router(router: APIRouter) -> APIRouter:
    declared: APIRouter = getattr(router, _DECLARED, router)
    return declared


def takes_application_gate(route: object) -> bool:
    return bool(getattr(route, _TAKEN, False))


def _require_gated_route(route: Any) -> None:
    path = getattr(route, "path", "")
    if isinstance(route, WebSocketRoute):
        if not hasattr(route.endpoint, "__canon_admission__"):
            raise ConfigurationError(
                f"Native WebSocket route {path!r} cannot take the application gate. "
                "Use @router.socket(path) or put it on Router(requires=public)."
            )
    elif not isinstance(route, APIRoute):
        raise ConfigurationError(
            f"Route {path!r} cannot take the application gate. Declare it as a "
            "router operation or put it on Router(requires=public)."
        )
