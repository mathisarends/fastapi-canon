from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from types import NoneType
from typing import Any, Self, Unpack

from fastapi import APIRouter
from fastapi.params import Depends

from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.error.contributions import (
    RegistryContributions,
    attach_error_registries,
)
from fastapi_canon.integration import attach_route
from fastapi_canon.routing import (
    AdmissionDependency,
    CanonRouter,
    Requirements,
    admission_requirements,
)
from fastapi_canon.websockets import (
    Limits,
    RpcDrain,
    RpcMiddlewareLike,
    WebSocketNamespace,
)
from fastapi_canon.websockets.definition import RpcDefinition, endpoint_name_for_path
from fastapi_canon.websockets.endpoints import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    ENDPOINT_ATTRIBUTE,
    SOURCE_NAMESPACE_ATTRIBUTE,
    RpcAnyEndpoint,
    RpcEndpoint,
)
from fastapi_canon.websockets.options import MountOptions

from .roots import registered_route
from .serving import context_type, endpoint_handler, observed_admission


@dataclass(frozen=True, slots=True, kw_only=True)
class RouterMount:
    path: str
    dependencies: Sequence[Depends]
    raises: tuple[AnyError, ...]
    name: str | None = None
    subprotocol: str | None = None
    version: int = 1
    context: Callable[..., Awaitable[Any]] | None = None
    middleware: Sequence[RpcMiddlewareLike] = ()
    limits: Limits | None = None
    drain: RpcDrain | None = None

    @classmethod
    def declare(
        cls,
        router: CanonRouter,
        path: str,
        *,
        requires: Requirements,
        raises: Sequence[AnyError],
        dependencies: Sequence[Depends],
        **options: Unpack[MountOptions],
    ) -> Self:
        gates = admission_requirements(
            requires, path=router.prefix + path, inherited=router.raises, raises=raises
        )
        gated = router.gate_errors
        inherited = (error for error in router.raises if error not in gated)
        return cls(
            path=path,
            dependencies=(*gates.dependencies, *dependencies),
            raises=tuple(dict.fromkeys((*inherited, *raises))),
            **options,
        )

    @property
    def context_class(self) -> type[Any]:
        return NoneType if self.context is None else context_type(self.context)

    def endpoint_name(self, prefix: str) -> str:
        if self.name is not None:
            return self.name
        return endpoint_name_for_path(prefix + self.path)

    def definition(self) -> RpcDefinition:
        return RpcDefinition(
            version=self.version,
            middleware=self.middleware,
            limits=self.limits,
            drain=self.drain,
        )


def mount_endpoint(
    router: APIRouter,
    endpoint: RpcAnyEndpoint,
    mount: RouterMount,
    *,
    source_namespaces: tuple[WebSocketNamespace, ...] = (),
) -> RegistryContributions:
    endpoint.service.freeze()
    handler = endpoint_handler(endpoint, mount.context)
    registries = tuple(_error_registries(endpoint, mount.dependencies))
    setattr(handler, ENDPOINT_ATTRIBUTE, endpoint)
    handler.__dict__["__canon_admission__"] = observed_admission(endpoint)
    if mount.name is None:
        handler.__dict__[DEFAULT_ENDPOINT_NAME_ATTRIBUTE] = True
    if source_namespaces:
        handler.__dict__[SOURCE_NAMESPACE_ATTRIBUTE] = source_namespaces
    attach_route(handler, registered_route(endpoint))
    attach_error_registries(handler, registries)
    router.add_api_websocket_route(
        mount.path, handler, name=endpoint.name, dependencies=mount.dependencies
    )
    return registries


def _error_registries(
    endpoint: RpcAnyEndpoint, dependencies: Sequence[Depends]
) -> Iterator[ErrorRegistry]:
    for dependency in dependencies:
        if isinstance(dependency, AdmissionDependency) and dependency.errors:
            yield ErrorRegistry(errors=dependency.errors)
    pending = list(endpoint.namespaces) if isinstance(endpoint, RpcEndpoint) else []
    while pending:
        namespace = pending.pop(0)
        if namespace.error_registry is not None:
            yield namespace.error_registry
        pending[:0] = namespace.children
