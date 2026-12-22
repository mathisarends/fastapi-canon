from __future__ import annotations

import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from dishka import AsyncContainer, Provider, Scope
from fastapi import APIRouter, FastAPI

from fastapi_canon.routing import (
    CanonRouter,
)
from fastapi_canon.traversal import iter_contract_routes

from .lifespans import ApplicationLifespan

if TYPE_CHECKING:
    from fastapi_canon.websockets.namespace import WebSocket


def websocket_type() -> type[WebSocket]:
    from fastapi_canon.websockets.namespace import WebSocket

    return WebSocket


def socket_router(socket: WebSocket) -> APIRouter:
    from fastapi_canon.websockets.adapters import mount_websocket

    router = CanonRouter()
    mount_websocket(router, socket)
    return router


def serves_websockets(routers: tuple[APIRouter, ...]) -> bool:
    if not websockets_imported():
        return False
    from fastapi_canon.websockets.endpoints import ENDPOINT_ATTRIBUTE

    for router in routers:
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            if hasattr(getattr(route, "endpoint", None), ENDPOINT_ATTRIBUTE):
                return True
    return False


def websockets_imported() -> bool:
    return "fastapi_canon.websockets" in sys.modules


def drain_provider() -> Provider:
    from fastapi_canon.websockets import Drain

    provider = Provider(scope=Scope.APP)
    provider.provide(Drain)
    return provider


def drain_lifespan(container: AsyncContainer) -> ApplicationLifespan:
    from fastapi_canon.websockets import Drain

    @asynccontextmanager
    async def drained(app: FastAPI) -> AsyncGenerator[None]:
        drain = await container.get(Drain)
        yield
        await drain.drain(timeout_seconds=0)

    return drained
