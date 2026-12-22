from collections.abc import Awaitable, Callable, Iterator
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.params import Depends as DependsParam

from fastapi_canon.error import ErrorRegistry
from fastapi_canon.error.contributions import (
    RegistryContributions,
    attach_error_registries,
)
from fastapi_canon.integration import attach_route
from fastapi_canon.websockets.connection import chain_rejections
from fastapi_canon.websockets.endpoints import (
    ENDPOINT_ATTRIBUTE,
    RpcAnyEndpoint,
    RpcEndpoint,
    endpoint_rejections,
)
from fastapi_canon.websockets.errors import ProtocolDefinitionError

from .custom import custom_handler
from .handlers import RouterHandlers
from .roots import registered_route
from .serving import middleware_dependency, reject_failures


class MountEndpoint:
    def __init__(self, router: APIRouter, handlers: RouterHandlers) -> None:
        self.router = router
        self.handlers = handlers
        self.registries: RegistryContributions = ()
        self._mounted: set[RpcAnyEndpoint] = set()

    def __call__(
        self,
        endpoint: RpcAnyEndpoint,
        handler: Callable[..., Awaitable[None]] | None,
    ) -> None:
        if endpoint in self._mounted:
            raise ProtocolDefinitionError(
                f"RPC endpoint {endpoint.name!r} is already mounted"
            )
        handlers = self.handlers
        handlers.check_context(endpoint)
        custom = handler is not None
        function = (
            handlers.handler(endpoint)
            if handler is None
            else custom_handler(handlers, endpoint, handler)
        )
        setattr(function, ENDPOINT_ATTRIBUTE, endpoint)
        function.__dict__["__canon_admission__"] = handlers.gate_admission
        attach_route(function, registered_route(endpoint, handlers, custom=custom))
        self.router.websocket(
            _route_path(self.router.prefix, endpoint),
            name=endpoint.name,
            dependencies=self._dependencies(endpoint, custom=custom),
        )(function)
        self.registries = (*self.registries, *_namespace_registries(endpoint))
        attach_error_registries(function, self.registries)
        self._mounted.add(endpoint)

    def _dependencies(
        self, endpoint: RpcAnyEndpoint, *, custom: bool
    ) -> list[DependsParam]:
        handlers = self.handlers
        defaults = handlers.defaults
        middleware = () if endpoint.service is handlers.service else defaults.middleware
        rejections = chain_rejections(
            defaults.rejections, endpoint_rejections(endpoint)
        )
        return [
            Depends(middleware_dependency(endpoint, middleware, custom=custom)),
            Depends(reject_failures(rejections)),
        ]


def _route_path(prefix: str, endpoint: RpcAnyEndpoint) -> str:
    path = endpoint.path
    if not path.startswith(prefix) or path[len(prefix) :][:1] not in ("", "/"):
        raise ProtocolDefinitionError(
            f"RPC endpoint path {path!r} is outside the router prefix {prefix!r}"
        )
    return path[len(prefix) :]


def _namespace_registries(endpoint: RpcAnyEndpoint) -> Iterator[ErrorRegistry]:
    pending: list[Any] = (
        list(endpoint.namespaces) if isinstance(endpoint, RpcEndpoint) else []
    )
    while pending:
        namespace = pending.pop(0)
        if namespace.error_registry is not None:
            yield namespace.error_registry
        pending[:0] = namespace.children
