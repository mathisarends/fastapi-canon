import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import NoneType
from typing import Any, Protocol, get_type_hints, runtime_checkable

from fastapi import WebSocket

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import (
    ADMISSION,
    Admission,
)
from fastapi_canon.websockets.dependencies import (
    RpcResolver,
    RpcResolverLike,
    as_resolver,
    call_scope,
)

from .contexts import ContextDependencies


@runtime_checkable
class FastApiResolver(Protocol):
    """Resolve RPC dependencies per WebSocket and prepare the context function.

    Pass ``Dishka`` from ``fastapi_canon.websockets.adapters.dishka``
    as ``resolver=`` to ``CanonWebSocketRouter`` to integrate Dishka.
    """

    def for_websocket(self, websocket: WebSocket) -> RpcResolverLike:
        """Return the dependency resolver for one WebSocket connection."""

    def dependency[FunctionT: Callable[..., Any]](
        self, function: FunctionT
    ) -> FunctionT:
        """Wrap a context function so FastAPI injects its dependencies."""


@dataclass(frozen=True, slots=True)
class Resolution:
    resolver: RpcResolverLike | None = None
    adapter: FastApiResolver | None = None

    @property
    def external(self) -> bool:
        return self.resolver is not None or self.adapter is not None

    def adapter_for(self, websocket: WebSocket) -> FastApiResolver | None:
        if self.adapter is not None:
            return self.adapter
        if (
            self.resolver is None
            and getattr(websocket.app.state, "dishka_container", None) is not None
        ):
            from .dishka import Dishka

            return Dishka()
        return None

    def resolver_for(self, websocket: WebSocket) -> RpcResolverLike | None:
        adapter = self.adapter_for(websocket)
        return (
            adapter.for_websocket(websocket) if adapter is not None else self.resolver
        )

    def wrap[FunctionT: Callable[..., Any]](self, function: FunctionT) -> FunctionT:
        return function if self.adapter is None else self.adapter.dependency(function)

    @asynccontextmanager
    async def preparation_scope(
        self, websocket: WebSocket
    ) -> AsyncGenerator[RpcResolver]:
        admission: Admission | None = websocket.scope.get(ADMISSION)
        if admission is not None:
            yield as_resolver(admission.resolve)
            return
        adapter = self.adapter_for(websocket)
        prepare = getattr(adapter, "preparation_scope", None)
        if prepare is not None:
            async with prepare(websocket) as resolver:
                yield resolver
            return
        async with call_scope(as_resolver(self.resolver_for(websocket))) as scoped:
            yield scoped


@dataclass(frozen=True, slots=True)
class RouterContext:
    dependency: Callable[..., Any] | None = None
    provided: type[Any] | None = None
    values: tuple[type[Any], ...] = ()

    def select(self, declared: type[Any] | None) -> type[Any]:
        if declared is not None and declared is not NoneType:
            return declared
        return NoneType if self.provided is None else self.provided


def resolution(resolver: RpcResolverLike | FastApiResolver | None) -> Resolution:
    match resolver:
        case FastApiResolver():
            return Resolution(adapter=resolver)
        case _:
            return Resolution(resolver=resolver)


def router_context(
    context: Callable[..., Awaitable[Any]] | None,
    hooks: Sequence[Callable[..., Any]],
    resolved: Resolution,
) -> RouterContext:
    if context is None:
        if hooks:
            raise ConfigurationError("hooks= requires a context= function")
        return RouterContext()
    context_type = _context_type(context)
    compiled = ContextDependencies(
        context, hooks, resolved.preparation_scope, resolved.wrap
    )
    return RouterContext(compiled.dependency, context_type, compiled.provided_types)


def _context_type(function: Callable[..., Any]) -> type[Any]:
    if not callable(function) or inspect.isclass(function):
        raise TypeError(f"context= expects an async function, got {function!r}")
    context_type = get_type_hints(function).get("return")
    if context_type in (Any, object, type(None)) or not inspect.isclass(context_type):
        raise TypeError(
            f"context= needs a concrete class as return annotation of "
            f"{getattr(function, '__qualname__', function)!r}, got {context_type!r}"
        )
    return context_type
