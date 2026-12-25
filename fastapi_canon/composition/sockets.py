from __future__ import annotations

import sys
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from dishka import AsyncContainer, Provider, Scope
from fastapi import APIRouter, FastAPI
from starlette.routing import BaseRoute

from fastapi_canon.diagnostics import WebSocketInfo
from fastapi_canon.integration import WebSocketSettings
from fastapi_canon.traversal import iter_contract_routes

from .lifespans import ApplicationLifespan


def serves_websockets(routers: tuple[APIRouter, ...]) -> bool:
    if not websockets_imported():
        return False
    from fastapi_canon.websockets.endpoints import ENDPOINT_ATTRIBUTE

    for router in routers:
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            if hasattr(getattr(route, "endpoint", None), ENDPOINT_ATTRIBUTE):
                return True
    return False


def describe_websockets(routes: Sequence[BaseRoute]) -> tuple[WebSocketInfo, ...]:
    if not websockets_imported():
        return ()
    from fastapi_canon.websockets.routes import inspect_websockets

    return inspect_websockets(routes)


def websockets_imported() -> bool:
    return "fastapi_canon.websockets" in sys.modules


def install_websocket_version(app: FastAPI, settings: WebSocketSettings | None) -> None:
    if settings is None:
        return
    from fastapi_canon.websockets.endpoints import install_contract_version

    install_contract_version(app, settings)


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
