from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from fastapi import APIRouter

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.routing import GateStep, HttpRouter
from fastapi_canon.routing.api_router import Router
from fastapi_canon.routing.webrtc_router import webrtc_sessions
from fastapi_canon.routing.websocket_router import (
    WebSocketRouter,
    canon_routers,
    websocket_bindings,
)

from .settings import SharedWebSocket

if TYPE_CHECKING:
    from fastapi_canon.integrations.base import IntegrationPart

from .inputs import WebSocket


def validate_root_router(router: APIRouter) -> None:
    sockets = (
        websocket_bindings(router) if isinstance(router, WebSocketRouter) else None
    )
    if sockets is not None and sockets.owned is not None:
        raise FeatureConfigurationError(
            "router_factory cannot own a WebSocket. Use Application(websocket=...) "
            "or declare the connection on a feature router."
        )
    has_mcp = isinstance(router, HttpRouter) and router.mcp.operations
    has_operations = has_mcp or (sockets is not None and sockets.has_operations)
    if router.routes or any(webrtc_sessions((router,))) or has_operations:
        raise FeatureConfigurationError(
            "router_factory must return a fresh APIRouter without routes or "
            "operations. Declare them on a feature router."
        )


def prefixed_router(prefix: str) -> Callable[[], APIRouter]:
    return partial(Router, prefix=prefix)


def prepare_connections(routers: Sequence[APIRouter]) -> None:
    if _declare_websockets(routers):
        from fastapi_canon.routing.connections import mount_router_websockets  # noqa: PLC0415 -- load the optional transport only when used

        mount_router_websockets(routers)


def router_sessions(routers: Sequence[APIRouter]) -> tuple[IntegrationPart, ...]:
    return tuple(webrtc_sessions(routers))


def shared_socket(
    features: Sequence[tuple[str, Sequence[APIRouter]]],
    settings: WebSocket | None,
    default: tuple[GateStep, ...] = (),
) -> SharedWebSocket | None:
    declared = any(_declare_websockets(routers) for _, routers in features)
    if settings is None and not declared:
        return None
    from fastapi_canon.routing.connections import shared_websocket  # noqa: PLC0415 -- load the optional transport only when used

    shared = shared_websocket(features, settings, default)
    if shared is None:
        return None
    return SharedWebSocket(shared.router, shared.owners)


def _declare_websockets(routers: Sequence[APIRouter]) -> bool:
    return any(
        websocket_bindings(router).declared for router, _ in canon_routers(routers)
    )
