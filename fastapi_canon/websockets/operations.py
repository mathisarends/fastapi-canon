from __future__ import annotations

from collections.abc import Callable, Sequence
from types import FunctionType
from typing import Any, overload

from fastapi_canon.error import AnyError
from fastapi_canon.routing import Requirements

from .namespace import WebSocketNamespace


class WebSocketOperations:
    def __init__(self, group: WebSocketNamespace) -> None:
        self._group = group

    @property
    def declared(self) -> bool:
        return bool(self._group.routes or self._group.streams)

    @property
    def group(self) -> WebSocketNamespace:
        return self._group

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

    def method(self, name: Any = None, /, **options: Any) -> Any:
        if isinstance(name, FunctionType):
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

    def stream(self, name: Any = None, /, **options: Any) -> Any:
        if isinstance(name, FunctionType):
            return self._group.stream(name)
        return self._group.stream(name, **options)
