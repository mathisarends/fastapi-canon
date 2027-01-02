from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType, NoneType
from typing import TYPE_CHECKING, Any, TypedDict, Unpack, cast

from fastapi import APIRouter, params
from fastapi.datastructures import DefaultPlaceholder
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from fastapi.types import IncEx
from starlette.routing import BaseRoute, get_name
from starlette.types import ASGIApp, Lifespan

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.contracts import BODY_LIMIT_EXTENSION, SUCCESS_EXTENSION
from fastapi_canon.error.contributions import attach_error_registries, error_registries
from fastapi_canon.error.openapi import InheritedContract
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.error.types import OpenAPIResponses
from fastapi_canon.errors import (
    ConfigurationError,
    ErrorConfigurationError,
    ResponseConfigurationError,
)
from fastapi_canon.response import CanonResponse
from fastapi_canon.traversal import included_router

from .declarations import answers_null, declared_operation_name, normalize_raises
from .gates import (
    Requirements,
    access_steps,
    enforced,
    gate_requirements,
    gate_steps,
    operation_inputs,
)
from .mcp_routes import McpRoutes
from .steps import GateStep

if TYPE_CHECKING:
    from typing_extensions import TypeForm

    type RouteDependency = params.Depends | TypeForm[Any]
else:
    RouteDependency = getattr(params, "Dependency", params.Depends)


_NAMESPACE_ATTRIBUTE = "__canon_namespace__"


class FormLimits(TypedDict, total=False):
    max_fields: int
    max_files: int
    max_part_size: int


class OpenAPIKwargs[DependencyT](TypedDict, total=False):
    tags: list[str | Enum] | None
    dependencies: Sequence[DependencyT] | None
    # smelt: ignore[typing/untyped-dict-field] -- FastAPI's responses
    responses: dict[int | str, dict[str, Any]] | None
    callbacks: list[BaseRoute] | None
    deprecated: bool | None
    include_in_schema: bool
    generate_unique_id_function: Callable[[APIRoute], str]
    max_body_size: int | None
    form_limits: FormLimits | None


class _IncludeRouterKwargs[DependencyT](OpenAPIKwargs[DependencyT], total=False):
    prefix: str
    default_response_class: type[Response]


class IncludeRouterKwargs(_IncludeRouterKwargs[RouteDependency]):
    pass


class FastAPIRouterKwargs[DependencyT](_IncludeRouterKwargs[DependencyT], total=False):
    routes: list[BaseRoute] | None
    redirect_slashes: bool
    default: ASGIApp | None
    dependency_overrides_provider: Any
    route_class: type[APIRoute]
    on_startup: Sequence[Callable[[], Any]] | None
    on_shutdown: Sequence[Callable[[], Any]] | None
    lifespan: Lifespan[Any] | None
    strict_content_type: bool


class HttpRouterKwargs(FastAPIRouterKwargs[RouteDependency], total=False):
    namespace: str | None
    raises: Sequence[ErrorDeclaration]
    http_statuses: Sequence[int]
    requires: Requirements


class RouteOptions[DependencyT](OpenAPIKwargs[DependencyT], total=False):
    status_code: int | None
    summary: str | None
    description: str | None
    response_description: str
    operation_id: str | None
    name: str | None
    # smelt: ignore[typing/untyped-dict-field] -- FastAPI's openapi_extra
    openapi_extra: dict[str, Any] | None


class _RouteKwargs[DependencyT](RouteOptions[DependencyT], total=False):
    response_model: Any
    response_model_include: IncEx | None
    response_model_exclude: IncEx | None
    response_model_by_alias: bool
    response_model_exclude_unset: bool
    response_model_exclude_defaults: bool
    response_model_exclude_none: bool
    response_class: type[Response]


class NativeRouteKwargs(_RouteKwargs[RouteDependency]):
    pass


class _APIRouteKwargs[DependencyT](_RouteKwargs[DependencyT], total=False):
    methods: list[str] | None


class _AddAPIRouteKwargs(_APIRouteKwargs[params.Depends], total=False):
    route_class_override: type[APIRoute] | None
    strict_content_type: bool


class NativeAPIRouteKwargs(_APIRouteKwargs[RouteDependency]):
    pass


@dataclass(frozen=True, slots=True)
class RouteProvenance:
    dependency_origins: Mapping[int, str]
    error_origins: Mapping[str, str]
    endpoint: Callable[..., object]
    error_registry: ErrorRegistry | None
    empty_response_status: int | None
    raises: tuple[AnyError, ...] = ()


def route_provenance(value: object) -> RouteProvenance | None:
    return value.provenance if isinstance(value, _RouteMetadata) else None


def declare_namespace(endpoint: Callable[..., Any], router: APIRouter) -> None:
    if isinstance(router, HttpRouter):
        endpoint.__dict__[_NAMESPACE_ATTRIBUTE] = router


def inherited_namespace(endpoint: object) -> str:
    router = getattr(endpoint, _NAMESPACE_ATTRIBUTE, None)
    return (router.inherited_namespace or "") if router is not None else ""


class HttpRouter(APIRouter):
    def __init__(
        self,
        *,
        namespace: str | None = None,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        **kwargs: Unpack[FastAPIRouterKwargs[RouteDependency]],
    ) -> None:
        _validate_namespace(namespace)
        self._namespace = namespace
        self._namespace_parent: HttpRouter | None = None
        gates = gate_requirements(requires, path=kwargs.get("prefix", ""))
        self.gate_dependencies = enforced(gates.dependencies)
        self.gate_steps = gate_steps(requires)
        self.gate_errors = gates.raises
        self.error_registry: ErrorRegistry | None = None
        self._included_error_registries: list[ErrorRegistry] = []
        self._mcp_routes = McpRoutes()
        self.declared_raises = normalize_raises(raises, parameter="raises")
        self.raises = self.declared_raises
        self.http_statuses = _normalize_http_statuses(http_statuses)
        self.declared_dependencies = tuple(kwargs.get("dependencies") or ())
        if gates.dependencies:
            self.raises = distinct_errors((*gates.raises, *self.raises))
            kwargs["dependencies"] = [
                *gates.dependencies,
                *(kwargs.get("dependencies") or ()),
            ]
        self._register_errors(self.raises)
        generate_id = kwargs.pop(
            "generate_unique_id_function", self._included_operation_id
        )
        super().__init__(**cast(FastAPIRouterKwargs[params.Depends], kwargs))
        self.generate_unique_id_function = generate_id
        if self.raises or self.http_statuses:
            self.callbacks = [
                *(self.callbacks or ()),
                InheritedContract(self.raises, self.http_statuses),
            ]

    @property
    def namespace(self) -> str | None:
        names = [
            name for name in (self.inherited_namespace, self.declared_namespace) if name
        ]
        return ".".join(names) or None

    @property
    def declared_namespace(self) -> str | None:
        return self._namespace

    @property
    def inherited_namespace(self) -> str | None:
        parent = self._namespace_parent
        return None if parent is None else parent.namespace

    @property
    def mcp(self) -> McpRoutes:
        return self._mcp_routes

    def default_mcp_gate(self, steps: tuple[GateStep, ...]) -> bool:
        operations = self._mcp_routes.requiring(steps)
        changed = operations is not self._mcp_routes
        self._mcp_routes = operations
        return changed

    @property
    def error_registries(self) -> tuple[ErrorRegistry, ...]:
        registries = (
            (() if self.error_registry is None else (self.error_registry,))
            + tuple(self._included_error_registries)
            + ()
        )
        return tuple({id(registry): registry for registry in registries}.values())

    def include_router(
        self, router: APIRouter, **kwargs: Unpack[IncludeRouterKwargs]
    ) -> None:
        self._name(router)
        super().include_router(
            router, **cast(_IncludeRouterKwargs[params.Depends], kwargs)
        )
        if isinstance(router, HttpRouter):
            self._included_error_registries.extend(router.error_registries)
        else:
            self._included_error_registries.extend(error_registries(router))

    def add_api_route(  # type: ignore[override]  # FastAPI also accepts its own default placeholders.
        self,
        path: str,
        endpoint: Callable[..., Any],
        **kwargs: Unpack[_AddAPIRouteKwargs],
    ) -> None:
        if answers_null(endpoint, kwargs):
            kwargs["response_model"] = NoneType
        kwargs["generate_unique_id_function"] = self._operation_id_generator(
            kwargs.get("generate_unique_id_function")
        )
        super().add_api_route(path, endpoint, **kwargs)

    def add_api_websocket_route(
        self,
        path: str,
        endpoint: Callable[..., Any],
        name: str | None = None,
        *,
        dependencies: Sequence[RouteDependency] | None = None,
    ) -> None:
        registries = (
            *error_registries(endpoint),
            *self.error_registries,
        )
        attach_error_registries(endpoint, registries)
        super().add_api_websocket_route(
            path,
            endpoint,
            name=name,
            dependencies=cast(Sequence[params.Depends] | None, dependencies),
        )

    def api_route[CallableT: Callable[..., Any]](  # noqa: C901 -- one branch per endpoint form
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeAPIRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        _declare_idempotence(kwargs, idempotent=idempotent)
        _declare_body_limit(kwargs)
        written = local_raises = normalize_raises(raises, parameter="raises")
        gates = gate_requirements(requires, path=self.prefix + path)
        steps = access_steps(
            (*self.gate_steps, *gate_steps(requires)),
            operation=f"Route {self.prefix + path!r}",
        )
        if gates.dependencies:
            local_raises = distinct_errors((*gates.raises, *local_raises))
            kwargs["dependencies"] = [
                *gates.dependencies,
                *(kwargs.get("dependencies") or ()),
            ]
        self._register_errors(local_raises)
        raw_response: object = response
        if raw_response is not None and not isinstance(raw_response, CanonResponse):
            msg = "response must be a fastapi_canon.CanonResponse instance or None"
            raise ResponseConfigurationError(msg)

        status_code = kwargs.get("status_code")
        if response is not None:
            if response.media_type is None and kwargs.get("response_model") is not None:
                msg = (
                    f"route {path!r} response_model conflicts with bodyless "
                    "CanonResponse"
                )
                raise ResponseConfigurationError(msg)
            if status_code is None:
                kwargs["status_code"] = response.status
            elif status_code != response.status:
                msg = (
                    f"route {path!r} declares response status {response.status}, but "
                    f"status_code is {status_code}"
                )
                raise ResponseConfigurationError(msg)
            kwargs.setdefault("response_class", _response_class(response))

        configured_responses = kwargs.pop("responses", None)
        kwargs["responses"] = self._responses_for_route(
            local_raises,
            http_statuses=_normalize_http_statuses(http_statuses),
            response=response,
            configured=configured_responses,
        )
        dependency_origins = {str(id(dep)): "router" for dep in self.dependencies}
        operation_dependencies = kwargs.get("dependencies") or ()
        for dependency in operation_dependencies:
            dependency_origins[str(id(dependency))] = "operation"
        error_origins = {str(id(error)): "operation" for error in local_raises}
        for error in self.raises:
            error_origins[str(id(error))] = "router"
        for dependency in gates.dependencies:
            dependency_origins[str(id(dependency))] = "operation.requires"
        for error in gates.raises:
            error_origins[str(id(error))] = "operation.requires"
        for dependency in self.gate_dependencies:
            dependency_origins[str(id(dependency))] = "router.requires"
        for error in self.gate_errors:
            error_origins[str(id(error))] = "router.requires"

        empty_response_status = (
            response.status
            if response is not None and response.media_type is None
            else None
        )

        def register(endpoint: CallableT) -> CallableT:
            operation_inputs(endpoint, steps, operation=self.prefix + path)
            configured: NativeAPIRouteKwargs = {
                **kwargs,
                "openapi_extra": _RouteMetadata(
                    kwargs.get("openapi_extra") or {},
                    dependency_origins,
                    error_origins,
                    endpoint,
                    self.error_registry,
                    empty_response_status=empty_response_status,
                    raises=written,
                ),
            }
            return super(HttpRouter, self).api_route(
                path, **cast(_APIRouteKwargs[params.Depends], configured)
            )(endpoint)

        return register

    def get[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "GET",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def put[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "PUT",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def post[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "POST",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def delete[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "DELETE",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def options[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "OPTIONS",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def head[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "HEAD",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def patch[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "PATCH",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def trace[CallableT: Callable[..., Any]](
        self,
        path: str,
        *,
        raises: Sequence[ErrorDeclaration] = (),
        http_statuses: Sequence[int] = (),
        requires: Requirements = (),
        idempotent: bool = False,
        response: CanonResponse | None = None,
        **kwargs: Unpack[NativeRouteKwargs],
    ) -> Callable[[CallableT], CallableT]:
        return self._method_route(
            "TRACE",
            path,
            raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            requires=requires,
            kwargs=kwargs,
        )

    def _operation_id_generator(
        self, configured: Callable[[APIRoute], str] | DefaultPlaceholder | None
    ) -> Callable[[APIRoute], str]:
        if configured is not None and not isinstance(configured, DefaultPlaceholder):
            return configured
        if self.generate_unique_id_function == self._included_operation_id:
            return self._declared_operation_id
        return self.generate_unique_id_function

    def _declared_operation_id(self, route: APIRoute) -> str:
        return self._qualified(declared_operation_name(route))

    def _included_operation_id(self, route: APIRoute) -> str:
        return self._qualified(get_name(route.endpoint))

    def _qualified(self, name: str) -> str:
        return f"{self.namespace}.{name}" if self.namespace is not None else name

    def _name(self, router: APIRouter) -> None:
        if not isinstance(router, HttpRouter):
            for child in filter(None, map(included_router, router.routes)):
                self._name(child)
            return
        named = router._namespace_parent
        if named is not None and named.namespace != self.namespace:
            raise ConfigurationError(
                "A router takes its namespace from one parent, but its parents "
                f"declare namespace={named.namespace!r} and "
                f"namespace={self.namespace!r}. Build one router for each parent."
            )
        router._namespace_parent = self

    def _register_errors(self, errors: Sequence[AnyError]) -> None:
        registry = self.error_registry
        if not errors or (
            registry is not None and all(registry.contains(error) for error in errors)
        ):
            return
        self.error_registry = ErrorRegistry.merge(
            *((registry,) if registry is not None else ()),
            ErrorRegistry(errors=errors),
            type_base=registry.type_base if registry is not None else None,
        )

    def _method_route[CallableT: Callable[..., Any]](
        self,
        method: str,
        path: str,
        raises: Sequence[ErrorDeclaration],
        *,
        http_statuses: Sequence[int],
        response: CanonResponse | None,
        requires: Requirements,
        idempotent: bool,
        kwargs: NativeRouteKwargs,
    ) -> Callable[[CallableT], CallableT]:
        return self.api_route(
            path,
            methods=[method],
            requires=requires,
            raises=raises,
            http_statuses=http_statuses,
            response=response,
            idempotent=idempotent,
            **kwargs,
        )

    def _responses_for_route(
        self,
        local_raises: tuple[AnyError, ...],
        *,
        http_statuses: tuple[int, ...],
        response: CanonResponse | None,
        configured: object,
    ) -> OpenAPIResponses:
        manual = _normalize_responses(configured)
        declared = distinct_errors((*self.raises, *local_raises))
        statuses = tuple(dict.fromkeys((*self.http_statuses, *http_statuses)))
        if declared or statuses:
            registry = self.error_registry
            if registry is None:
                registry = ErrorRegistry(errors=[])
            canon = registry.responses(
                *declared, http_statuses=statuses, success=response
            )
            if response is not None:
                canon[response.status].pop(SUCCESS_EXTENSION, None)
        elif response is not None:
            canon = {response.status: response.as_openapi()}
        else:
            return manual

        inherited_statuses = {_status_key(status) for status in self.responses}
        manual_statuses = {_status_key(status) for status in manual}
        for status in canon:
            normalized = _status_key(status)
            if normalized in inherited_statuses or normalized in manual_statuses:
                msg = (
                    f"Canon response status {status} conflicts with a FastAPI "
                    "responses declaration"
                )
                raise ResponseConfigurationError(msg)
        return {**manual, **canon}


def distinct_errors(errors: Sequence[AnyError]) -> tuple[AnyError, ...]:
    return normalize_raises(errors, parameter="raises")


def _declare_idempotence(options: NativeAPIRouteKwargs, *, idempotent: bool) -> None:
    values = options.get("openapi_extra") or {}
    if type(idempotent) is not bool:
        raise ConfigurationError("idempotent must be a boolean")
    if "x-canon-idempotent" in values:
        raise ConfigurationError("Use idempotent= instead of x-canon-idempotent")
    if idempotent:
        options["openapi_extra"] = {**values, "x-canon-idempotent": True}


def _declare_body_limit(options: NativeAPIRouteKwargs) -> None:
    if options.get("max_body_size") is not None:
        values = options.get("openapi_extra") or {}
        options["openapi_extra"] = {**values, BODY_LIMIT_EXTENSION: True}


class _RouteMetadata(dict[str, Any]):
    def __init__(
        self,
        values: Mapping[str, Any],
        dependencies: dict[str, str],
        errors: dict[str, str],
        endpoint: Callable[..., object],
        registry: ErrorRegistry | None,
        *,
        empty_response_status: int | None,
        raises: tuple[AnyError, ...],
    ) -> None:
        super().__init__(values)
        dependency_ids = {int(key): value for key, value in dependencies.items()}
        self.provenance = RouteProvenance(
            MappingProxyType(dependency_ids),
            MappingProxyType(dict(errors)),
            getattr(endpoint, "__canon_declared_endpoint__", endpoint),
            registry,
            empty_response_status,
            raises,
        )


def _normalize_responses(value: object) -> OpenAPIResponses:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        msg = "responses must be a mapping or None"
        raise ResponseConfigurationError(msg)
    return dict(value)


def _status_key(value: object) -> str:
    return str(value)


def _response_class(response: CanonResponse) -> type[Response]:
    media_type = response.media_type
    if media_type == "application/json" or (
        media_type is not None and media_type.endswith("+json")
    ):
        return JSONResponse
    return Response


def _normalize_http_statuses(values: Sequence[int]) -> tuple[int, ...]:
    raw_values: object = values
    if isinstance(raw_values, str) or not isinstance(raw_values, Sequence):
        raise ErrorConfigurationError(
            "http_statuses must be a sequence of HTTP statuses"
        )
    for index, status in enumerate(values):
        if (
            not isinstance(status, int)
            or isinstance(status, bool)
            or not 400 <= status <= 599
        ):
            raise ErrorConfigurationError(
                f"http_statuses[{index}] must be between 400 and 599"
            )
    return tuple(dict.fromkeys(values))


def _validate_namespace(namespace: str | None) -> None:
    if namespace is not None and (
        not isinstance(namespace, str)
        or any(
            not part.isidentifier() or part.startswith("_")
            for part in namespace.split(".")
        )
    ):
        raise ConfigurationError("namespace must be a dotted public identifier or None")
