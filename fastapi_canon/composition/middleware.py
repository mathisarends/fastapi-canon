from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

from fastapi_canon.diagnostics import qualified_name
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import LoggingIntegration

from .lifespans import (
    callable_injection,
    read_signature,
)
from .settings import configured_logging, find_integration

if TYPE_CHECKING:
    from .configuration import CompositionConfig


def middleware_dependencies(declared: Middleware) -> tuple[tuple[str, Any], ...]:
    owner = f"middleware {qualified_name(declared.cls)}"
    try:
        names = tuple(read_signature(declared.cls).parameters)
    except (TypeError, ValueError):
        return ()
    keywords = map(str, declared.kwargs)
    supplied = frozenset((*names[1 : 1 + len(declared.args)], *keywords))
    injection = callable_injection(declared.cls, owner=owner, supplied=supplied)
    conflicts = sorted(name for name, _ in injection.dependencies if name in supplied)
    if conflicts:
        msg = f"{owner} injects {', '.join(conflicts)}; do not also pass it explicitly"
        raise FeatureConfigurationError(msg)
    return injection.dependencies


def install_middleware(
    app: FastAPI,
    declared: tuple[Middleware, ...],
    *,
    outer: tuple[Middleware, ...],
) -> tuple[Lifespan[FastAPI], ...]:
    startup = _StartupFailure()
    bound = tuple(_bind(app, entry, startup) for entry in declared)
    bound_outer = tuple(_bind(app, entry, startup) for entry in outer)
    app.user_middleware[:0] = bound
    if bound_outer:
        _wrap_middleware_stack(app, bound_outer)
    injected = any(
        entry is not original
        for entry, original in zip(
            (*bound, *bound_outer), (*declared, *outer), strict=True
        )
    )
    return (startup,) if injected else ()


def install_request_records(app: FastAPI, composition: CompositionConfig) -> None:
    if find_integration(composition.integrations, LoggingIntegration) is None:
        return
    from fastapi_canon.integrations.logging.requests import install_request_logging  # noqa: PLC0415 -- load the optional transport only when used

    logging = configured_logging(composition.integrations)
    requests = logging.requests if logging else None
    install_request_logging(app, requests)


def _wrap_middleware_stack(app: FastAPI, declared: tuple[Middleware, ...]) -> None:
    build = app.build_middleware_stack

    def build_with_outer_middleware() -> ASGIApp:
        stack = build()
        for entry in reversed(declared):
            stack = entry.cls(stack, *entry.args, **entry.kwargs)
        return stack

    app.build_middleware_stack = build_with_outer_middleware  # type: ignore[method-assign]  # keeps later add_middleware() calls working


def _bind(app: FastAPI, declared: Middleware, startup: _StartupFailure) -> Middleware:
    dependencies = middleware_dependencies(declared)
    if not dependencies:
        return declared
    return Middleware(
        _InjectedMiddleware,
        application=app,
        declared=declared,
        dependencies=dependencies,
        startup=startup,
    )


class _StartupFailure:
    def __init__(self) -> None:
        self.error: Exception | None = None

    @asynccontextmanager
    async def __call__(self, _app: FastAPI) -> AsyncGenerator[None, None]:
        error, self.error = self.error, None
        if error is not None:
            raise error
        yield


class _InjectedMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        application: FastAPI,
        declared: Middleware,
        dependencies: tuple[tuple[str, Any], ...],
        startup: _StartupFailure,
    ) -> None:
        self._app = app
        self._application = application
        self._declared = declared
        self._dependencies = dependencies
        self._startup = startup
        self._instance: ASGIApp | None = None
        self._lock = asyncio.Lock()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            instance = await self._resolved()
        except Exception as error:
            if scope["type"] != "lifespan":
                raise
            self._startup.error = self._startup.error or error
            await self._app(scope, receive, send)
            return
        await instance(scope, receive, send)

    async def _resolved(self) -> ASGIApp:
        if self._instance is not None:
            return self._instance
        async with self._lock:
            if self._instance is None:
                container = self._application.state.dishka_container
                services = {
                    name: await container.get(dependency)
                    for name, dependency in self._dependencies
                }
                self._instance = self._declared.cls(
                    self._app,
                    *self._declared.args,
                    **self._declared.kwargs,
                    **services,
                )
            return self._instance
