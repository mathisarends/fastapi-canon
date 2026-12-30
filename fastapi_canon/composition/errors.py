from collections.abc import Iterator, Mapping, Sequence

from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.error import ErrorDeclaration
from fastapi_canon.error.contributions import error_registries
from fastapi_canon.error.openapi import InheritedContract
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.routing import (
    normalize_raises,
    route_provenance,
)
from fastapi_canon.traversal import iter_contract_routes


def with_feature_errors(router: APIRouter, errors: tuple[AnyError, ...]) -> APIRouter:
    if not errors:
        return router
    wrapper = APIRouter()
    marker = InheritedContract((), (), feature_errors=errors)
    wrapper.include_router(router, callbacks=[marker])
    return wrapper


def declared_errors(
    errors: Sequence[ErrorDeclaration], *, owner: str
) -> tuple[AnyError, ...]:
    try:
        return normalize_raises(errors, parameter=f"{owner} raises")
    except ErrorConfigurationError as error:
        raise FeatureConfigurationError(str(error)) from error


def exception_handler_map(
    handlers: Mapping[type[Exception], ExceptionHandler] | None, *, owner: str
) -> Mapping[type[Exception], ExceptionHandler]:
    raw_handlers: object = handlers
    if raw_handlers is None:
        return _HandlerMap({})
    if not isinstance(raw_handlers, Mapping):
        raise FeatureConfigurationError(
            f"{owner} exception_handlers must be a mapping of "
            "exception classes to handlers"
        )
    normalized: dict[type[Exception], ExceptionHandler] = {}
    for key, handler in raw_handlers.items():
        exception = _handled_exception(key, owner=owner)
        if not callable(handler):
            raise FeatureConfigurationError(
                f"{owner} exception handler for "
                f"{exception.__qualname__} must be callable"
            )
        normalized[exception] = handler
    return _HandlerMap(normalized)


def feature_error_registry(
    name: str,
    routers: tuple[APIRouter, ...],
    errors: tuple[AnyError, ...],
    *,
    parts: Sequence[object],
) -> ErrorRegistry | None:
    registries: list[tuple[str, ErrorRegistry]] = []
    for part in parts:
        registries.extend(contributed_errors(name, part))
    if errors:
        registries.append((name, ErrorRegistry(errors=errors)))
    router_errors = collect_router_errors(routers, feature_name=name)
    if router_errors is not None:
        registries.append((name, router_errors))
    return merge_errors(tuple(registries), name=name, type_base=None)


def contributed_errors(
    name: str, source: object
) -> tuple[tuple[str, ErrorRegistry], ...]:
    return tuple((name, registry) for registry in error_registries(source))


def collect_router_errors(
    routers: tuple[APIRouter, ...], *, feature_name: str
) -> ErrorRegistry | None:
    registries: list[tuple[str, ErrorRegistry]] = []
    seen: set[int] = set()
    for router in routers:
        contributions = list(error_registries(router))
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            metadata = getattr(route, "openapi_extra", None)
            provenance = route_provenance(metadata)
            registry = provenance.error_registry if provenance is not None else None
            if registry is not None:
                contributions.append(registry)
            contributions.extend(error_registries(route.endpoint))
        for registry in contributions:
            if id(registry) in seen:
                continue
            seen.add(id(registry))
            registries.append((feature_name, registry))
    return merge_errors(
        tuple(registries),
        name=f"{feature_name}-routers" if len(registries) > 1 else None,
        type_base=None,
    )


def merge_errors(
    registries: tuple[tuple[str, ErrorRegistry], ...],
    *,
    name: str | None,
    type_base: str | None,
) -> ErrorRegistry | None:
    if not registries:
        return None
    distinct: list[tuple[str, ErrorRegistry]] = []
    seen: set[int] = set()
    for contribution in registries:
        if id(contribution[1]) in seen:
            continue
        seen.add(id(contribution[1]))
        distinct.append(contribution)
    registries = tuple(distinct)
    inferred_base = type_base
    registry_bases = {registry.type_base for _, registry in registries}
    if inferred_base is None and len(registry_bases) == 1:
        inferred_base = next(iter(registry_bases))
    members = [registry for _, registry in registries]
    try:
        return ErrorRegistry.merge(
            *members,
            name=name,
            type_base=inferred_base,
        )
    except ErrorConfigurationError as error:
        feature_names = ", ".join(repr(feature_name) for feature_name, _ in registries)
        msg = f"error catalogs from features {feature_names} are incompatible: {error}"
        raise FeatureConfigurationError(msg) from error


def _handled_exception(exception: object, *, owner: str) -> type[Exception]:
    if not isinstance(exception, type) or not issubclass(exception, Exception):
        raise FeatureConfigurationError(
            f"{owner} exception_handlers keys must be Exception subclasses"
        )
    return exception


class _HandlerMap(Mapping[type[Exception], ExceptionHandler]):
    __slots__ = ("_handlers",)

    def __init__(self, handlers: dict[type[Exception], ExceptionHandler]) -> None:
        self._handlers = dict(handlers)

    def __getitem__(self, key: type[Exception]) -> ExceptionHandler:
        return self._handlers[key]

    def __iter__(self) -> Iterator[type[Exception]]:
        return iter(self._handlers)

    def __len__(self) -> int:
        return len(self._handlers)

    def __hash__(self) -> int:
        return hash(tuple(self._handlers.items()))

    def __repr__(self) -> str:
        return repr(self._handlers)
