from __future__ import annotations

from collections.abc import Callable
from typing import Any, Unpack

from fastapi_canon.routing import keyword_decorator

from .groups import OperationGroup
from .options import MethodKwargs, StreamKwargs


class WebSocketRoutes:
    def __init__(self, group: OperationGroup) -> None:
        self._group = group

    @keyword_decorator("router.ws.method")
    def method[Handler: Callable[..., Any]](
        self, *, name: str | None = None, **options: Unpack[MethodKwargs]
    ) -> Callable[[Handler], Handler]:
        return self._group.method(name=name, **options)

    @keyword_decorator("router.ws.stream")
    def stream[Handler: Callable[..., Any]](
        self, *, name: str | None = None, **options: Unpack[StreamKwargs]
    ) -> Callable[[Handler], Handler]:
        return self._group.stream(name=name, **options)
