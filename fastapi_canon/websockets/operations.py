from __future__ import annotations

from collections.abc import Callable, Sequence
from types import FunctionType
from typing import Any, Unpack, overload

from fastapi_canon.error import AnyError
from fastapi_canon.routing import Requirements, reject_direct_options

from .namespace import WebSocketNamespace
from .options import MethodOptions, StreamOptions


class WebSocketRoutes:
    def __init__(self, group: WebSocketNamespace) -> None:
        self._group = group

    @overload
    def method[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def method[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        summary: str | None = None,
        raises: Sequence[AnyError] = (),
        requires: Requirements = (),
        timeout_seconds: float | None = ...,
        idempotent: bool = False,
    ) -> Callable[[Handler], Handler]: ...

    def method(self, name: Any = None, /, **options: Unpack[MethodOptions]) -> Any:
        if isinstance(name, FunctionType):
            reject_direct_options("router.ws.method", name, options)
            return self._group.method(name)
        return self._group.method(name, **options)

    @overload
    def stream[Handler: Callable[..., Any]](self, function: Handler, /) -> Handler: ...

    @overload
    def stream[Handler: Callable[..., Any]](
        self,
        name: str | None = None,
        /,
        *,
        summary: str | None = None,
        raises: Sequence[AnyError] = (),
        requires: Requirements = (),
    ) -> Callable[[Handler], Handler]: ...

    def stream(self, name: Any = None, /, **options: Unpack[StreamOptions]) -> Any:
        if isinstance(name, FunctionType):
            reject_direct_options("router.ws.stream", name, options)
            return self._group.stream(name)
        return self._group.stream(name, **options)
