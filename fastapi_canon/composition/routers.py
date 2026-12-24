from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from fastapi import APIRouter

from fastapi_canon.routing.api_router import Router
from fastapi_canon.routing.websocket_router import canon_routers

from .settings import SharedWebSocket

if TYPE_CHECKING:
    from fastapi_canon.integration import WebSocketSettings


def prefixed_router(prefix: str) -> Callable[[], APIRouter]:
    return partial(Router, prefix=prefix)


def mount_websockets(routers: Sequence[APIRouter]) -> None:
    if not _declare_websockets(routers):
        return
    from fastapi_canon.routing.connections import mount_router_websockets

    mount_router_websockets(routers)


def shared_socket(
    features: Sequence[tuple[str, Sequence[APIRouter]]],
    settings: WebSocketSettings | None,
) -> SharedWebSocket | None:
    declared = any(_declare_websockets(routers) for _, routers in features)
    if settings is None and not declared:
        return None
    from fastapi_canon.routing.connections import shared_websocket

    shared = shared_websocket(features, settings)
    if shared is None:
        return None
    return SharedWebSocket(shared.router, shared.owners)


def _declare_websockets(routers: Sequence[APIRouter]) -> bool:
    return any(router.declares_websocket for router, _ in canon_routers(routers))
