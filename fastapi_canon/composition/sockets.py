from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

from fastapi_canon.routing import (
    CanonRouter,
)

if TYPE_CHECKING:
    from fastapi_canon.websockets import WebSocket


def websocket_type() -> type[WebSocket]:
    from fastapi_canon.websockets import WebSocket

    return WebSocket


def mounted_router(router: APIRouter | WebSocket) -> APIRouter:
    if isinstance(router, APIRouter):
        return router
    from fastapi_canon.websockets.adapters import mount_websocket

    mounted = CanonRouter()
    mount_websocket(mounted, router)
    return mounted
