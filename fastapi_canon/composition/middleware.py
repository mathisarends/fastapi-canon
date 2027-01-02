from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, cast

from dishka import AsyncContainer
from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.body_limit import MAX_BODY_SIZE_SCOPE_KEY
from starlette.middleware.errors import ServerErrorMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Lifespan, Message, Receive, Scope, Send

from fastapi_canon.diagnostics import qualified_name
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import LoggingIntegration
from fastapi_canon.references import (
    FieldRef,
    nested_references,
    nested_setting_value,
    unresolvable_references,
)

from .environment import read_setting
from .lifespans import (
    callable_injection,
    read_signature,
)
from .settings import configured_logging, find_integration, unique_instances

if TYPE_CHECKING:
    from .configuration import CompositionConfig

type _HttpExceptionHandler = Callable[
    [Request, Exception], Response | Awaitable[Response]
]


def declared_middleware(values: Sequence[Middleware]) -> tuple[Middleware, ...]:
    entries = unique_instances(values, Middleware, "middleware")
    for entry in entries:
        for argument, value in (("its factory", entry.cls), *_arguments(entry)):
            for label in unresolvable_references(value):
                raise FeatureConfigurationError(
                    f"{_argument_label(entry, argument)} cannot resolve {label}. "
                    "Pass ref(Settings).field as the argument or inside a list, "
                    "tuple, set or dict."
                )
    return entries


def middleware_references(declared: Middleware) -> tuple[tuple[str, FieldRef], ...]:
    found: dict[tuple[str, FieldRef], None] = {}
    for argument, value in _arguments(declared):
        label = _argument_label(declared, argument)
        found.update(((label, field), None) for field in nested_references(value))
    return tuple(found)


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
    app: FastAPI, declared: tuple[Middleware, ...]
) -> tuple[Lifespan[FastAPI], ...]:
    startup = _StartupFailure()
    bound = tuple(_bind(app, entry, startup) for entry in declared)
    if bound:
        _wrap_middleware_stack(app, bound)
    deferred = any(
        entry is not original for entry, original in zip(bound, declared, strict=True)
    )
    return (startup,) if deferred else ()


def install_request_records(app: FastAPI, composition: CompositionConfig) -> None:
    if find_integration(composition.integrations, LoggingIntegration) is None:
        return
    from fastapi_canon.integrations.logging.requests import install_request_logging  # noqa: PLC0415 -- load the optional transport only when used

    logging = configured_logging(composition.integrations)
    requests = logging.requests if logging else None
    install_request_logging(app, requests)


def _arguments(declared: Middleware) -> Iterator[tuple[str, object]]:
    try:
        names = tuple(read_signature(declared.cls).parameters)[1:]
    except (TypeError, ValueError):
        names = ()
    for index, value in enumerate(declared.args):
        name = names[index] if index < len(names) else f"argument {index + 1}"
        yield name, value
    yield from declared.kwargs.items()


def _resolved_arguments(declared: Middleware, container: AsyncContainer) -> Any:
    values: dict[FieldRef, object] = {}
    for argument, field in middleware_references(declared):
        try:
            values[field] = read_setting(container, field)
        except FeatureConfigurationError as error:
            raise FeatureConfigurationError(f"{argument}: {error}") from None
    return nested_setting_value((declared.args, declared.kwargs), values.__getitem__)


def _argument_label(declared: Middleware, argument: str) -> str:
    return f"Middleware {qualified_name(declared.cls)} {argument}"


def _wrap_middleware_stack(app: FastAPI, declared: tuple[Middleware, ...]) -> None:
    build = app.build_middleware_stack

    def build_with_declared_middleware() -> ASGIApp:
        stack = build()
        for entry in reversed(declared):
            stack = entry.cls(stack, *entry.args, **entry.kwargs)
        if app.max_body_size is not None:
            stack = _MiddlewareBodyLimit(
                stack, app.max_body_size, _http_exception_handler(app)
            )
        return ServerErrorMiddleware(
            stack, handler=_unhandled_error_handler(app), debug=app.debug
        )

    app.build_middleware_stack = build_with_declared_middleware  # type: ignore[method-assign]  # keeps later add_middleware() calls working


def _bind(app: FastAPI, declared: Middleware, startup: _StartupFailure) -> Middleware:
    dependencies = middleware_dependencies(declared)
    if not dependencies and not middleware_references(declared):
        return declared
    return Middleware(
        _DeferredMiddleware,
        application=app,
        declared=declared,
        dependencies=dependencies,
        startup=startup,
    )


def _unhandled_error_handler(app: FastAPI) -> Callable[..., Any] | None:
    selected = None
    for key, handler in app.exception_handlers.items():
        if key in (500, Exception):
            selected = handler
    return selected


def _http_exception_handler(app: FastAPI) -> _HttpExceptionHandler:
    handler = app.exception_handlers.get(HTTPException, http_exception_handler)
    return cast(_HttpExceptionHandler, handler)


class _BodyTooLarge(Exception):
    pass


def _only_body_too_large(error: Exception) -> bool:
    if isinstance(error, ExceptionGroup):
        return error.split(_BodyTooLarge)[1] is None
    return isinstance(error, _BodyTooLarge)


class _MiddlewareBodyLimit:
    def __init__(
        self, app: ASGIApp, limit: int, handler: _HttpExceptionHandler
    ) -> None:
        self._app = app
        self._limit = limit
        self._handler = handler

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = _LimitedBody(scope, receive, send, self._limit)
        try:
            await self._app(scope, body.receive, body.send)
        except Exception as error:
            if body.response_started or not _only_body_too_large(error):
                raise
            response = self._handler(
                Request(scope), HTTPException(413, "Content Too Large")
            )
            if isawaitable(response):
                response = await response
            await response(scope, receive, send)


class _LimitedBody:
    def __init__(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        self.response_started = False
        self._scope = scope
        self._receive = receive
        self._send = send
        self._limit = limit
        self._received = 0
        self._announced = _content_length(scope)

    async def receive(self) -> Message:
        enforced = MAX_BODY_SIZE_SCOPE_KEY not in self._scope
        if enforced and self._announced > self._limit:
            raise _BodyTooLarge
        message = await self._receive()
        if message["type"] == "http.request":
            self._received += len(message.get("body", b""))
            if enforced and self._received > self._limit:
                raise _BodyTooLarge
        return message

    async def send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.response_started = True
        await self._send(message)


def _content_length(scope: Scope) -> int:
    try:
        return int(Headers(scope=scope).get("content-length", "0"))
    except ValueError:
        return 0


class _StartupFailure:
    def __init__(self) -> None:
        self.error: Exception | None = None

    @asynccontextmanager
    async def __call__(self, _app: FastAPI) -> AsyncGenerator[None, None]:
        error, self.error = self.error, None
        if error is not None:
            raise error
        yield


class _DeferredMiddleware:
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
                args, options = _resolved_arguments(self._declared, container)
                self._instance = self._declared.cls(
                    self._app, *args, **options, **services
                )
            return self._instance
