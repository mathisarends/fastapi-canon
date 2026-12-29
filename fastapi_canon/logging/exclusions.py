from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from fastapi_canon.errors import FeatureConfigurationError


@runtime_checkable
class _Connection(Protocol):
    @property
    def path(self) -> str: ...


type Handler = Callable[..., object]
type Reference = str | Handler | _Connection


def references(routes: Sequence[Reference]) -> tuple[Reference, ...]:
    if not isinstance(routes, (tuple, list)) or any(
        not (
            route.startswith("/")
            if isinstance(route, str)
            else callable(route) or isinstance(route, _Connection)
        )
        for route in routes
    ):
        raise FeatureConfigurationError(
            "exclude_success expects route templates, endpoints or sockets"
        )
    return tuple(routes)


def job_handlers(handlers: Sequence[Handler]) -> tuple[Handler, ...]:
    if not isinstance(handlers, (tuple, list)) or not all(
        callable(handler) for handler in handlers
    ):
        raise FeatureConfigurationError("jobs.exclude_success expects job handlers")
    return tuple(handlers)
