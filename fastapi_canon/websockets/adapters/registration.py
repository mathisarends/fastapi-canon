from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Self, Unpack

from fastapi import APIRouter
from fastapi.params import Depends

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.contributions import (
    RegistryContributions,
    attach_error_registries,
)
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.routing import (
    AdmissionDependency,
    HttpRouter,
    Requirements,
    admission_requirements,
    declare_namespace,
    normalize_raises,
)
from fastapi_canon.websocket_kwargs import MountKwargs
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.endpoints import (
    DEFAULT_ENDPOINT_NAME_ATTRIBUTE,
    ENDPOINT_ATTRIBUTE,
    SOURCE_GROUP_ATTRIBUTE,
    AnyEndpoint,
    MethodEndpoint,
    mounted_errors,
    route_name,
)
from fastapi_canon.websockets.groups import OperationGroup
from fastapi_canon.websockets.mounting import LocateEndpoint, endpoint_name_for_path

from .roots import attach_dependency_roots
from .serving import endpoint_handler, observed_admission


@dataclass(frozen=True, slots=True, kw_only=True)
class RouterMount:
    path: str
    dependencies: Sequence[Depends]
    raises: tuple[AnyError, ...]
    name: str | None = None
    subprotocol: str | None = None
    version: int | None = None
    middleware: Sequence[Middleware] = ()
    limits: Limits | None = None

    @classmethod
    def declare(
        cls,
        router: HttpRouter,
        path: str,
        *,
        requires: Requirements,
        raises: Sequence[ErrorDeclaration],
        **options: Unpack[MountKwargs],
    ) -> Self:
        gates = admission_requirements(
            requires, path=router.prefix + path, inherited=router.raises, raises=raises
        )
        return cls(
            path=path,
            dependencies=gates.dependencies,
            raises=normalize_raises(
                (*router.declared_raises, *raises), parameter="raises"
            ),
            **options,
        )

    def endpoint_name(self, prefix: str) -> str:
        if self.name is not None:
            return self.name
        return endpoint_name_for_path(prefix + self.path)

    def definition(self) -> ServiceDefinition:
        return ServiceDefinition(
            version=self.version,
            middleware=self.middleware,
            limits=self.limits,
        )


def mount_endpoint(
    router: APIRouter,
    endpoint: AnyEndpoint,
    mount: RouterMount,
    *,
    source_groups: tuple[tuple[OperationGroup, str], ...] = (),
) -> RegistryContributions:
    mounted_errors(endpoint, mount.dependencies)
    endpoint.service.freeze()
    locate = LocateEndpoint(endpoint)
    handler = endpoint_handler(locate)
    registries = tuple(_error_registries(endpoint, mount.dependencies))
    setattr(handler, ENDPOINT_ATTRIBUTE, endpoint)
    handler.__dict__["__canon_admission__"] = observed_admission(locate)
    if mount.name is None:
        handler.__dict__[DEFAULT_ENDPOINT_NAME_ATTRIBUTE] = True
    if source_groups:
        handler.__dict__[SOURCE_GROUP_ATTRIBUTE] = source_groups
    if not isinstance(endpoint, MethodEndpoint):
        declare_namespace(handler, router)
    attach_dependency_roots(handler, endpoint)
    attach_error_registries(handler, registries)
    router.add_api_websocket_route(
        mount.path, handler, name=route_name(endpoint), dependencies=mount.dependencies
    )
    return registries


def _error_registries(
    endpoint: AnyEndpoint, dependencies: Sequence[Depends]
) -> Iterator[ErrorRegistry]:
    for dependency in dependencies:
        if isinstance(dependency, AdmissionDependency) and dependency.errors:
            yield ErrorRegistry(errors=dependency.errors)
    pending = list(endpoint.groups) if isinstance(endpoint, MethodEndpoint) else []
    while pending:
        namespace = pending.pop(0)
        if namespace.error_registry is not None:
            yield namespace.error_registry
        pending[:0] = namespace.children
