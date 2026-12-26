from __future__ import annotations

import sys
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from dishka import AsyncContainer, Provider, Scope
from fastapi import APIRouter, FastAPI
from starlette.routing import BaseRoute

from fastapi_canon.diagnostics import WebSocketInfo
from fastapi_canon.traversal import iter_contract_routes

from .inputs import WebSocket
from .lifespans import ApplicationLifespan


def serves_websockets(routers: tuple[APIRouter, ...]) -> bool:
    if not websockets_imported():
        return False
    from fastapi_canon.websockets.endpoints import ENDPOINT_ATTRIBUTE  # noqa: PLC0415 -- load the optional transport only when used

    for router in routers:
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            if hasattr(getattr(route, "endpoint", None), ENDPOINT_ATTRIBUTE):
                return True
    return False


def describe_websockets(routes: Sequence[BaseRoute]) -> tuple[WebSocketInfo, ...]:
    if not websockets_imported():
        return ()
    from fastapi_canon.websockets.routes import inspect_websockets  # noqa: PLC0415 -- load the optional transport only when used

    return inspect_websockets(routes)


def reject_long_close_reasons(routes: Sequence[BaseRoute]) -> None:
    if not websockets_imported():
        return
    from fastapi_canon.websockets.routes import validate_close_reasons  # noqa: PLC0415 -- load the optional transport only when used

    validate_close_reasons(routes)


def websockets_imported() -> bool:
    return "fastapi_canon.websockets" in sys.modules


def install_websocket_version(app: FastAPI, settings: WebSocket | None) -> None:
    if settings is None:
        return
    from fastapi_canon.websockets.endpoints import install_contract_version  # noqa: PLC0415 -- load the optional transport only when used

    install_contract_version(app, settings)


def drain_provider() -> Provider:
    from fastapi_canon.websockets import Drain  # noqa: PLC0415 -- load the optional transport only when used

    provider = Provider(scope=Scope.APP)
    provider.provide(Drain)
    return provider


def drain_lifespan(container: AsyncContainer) -> ApplicationLifespan:
    from fastapi_canon.websockets import Drain  # noqa: PLC0415 -- load the optional transport only when used

    @asynccontextmanager
    async def drained(_app: FastAPI) -> AsyncGenerator[None]:
        drain = await container.get(Drain)
        yield
        await drain.drain(timeout_seconds=0)

    return drained
