from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from fastapi import APIRouter
from starlette.types import ExceptionHandler

from fastapi_canon.error import AnyError, ErrorRegistry
from fastapi_canon.error.contributions import error_registries
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.routing import (
    normalize_raises,
    route_provenance,
)
from fastapi_canon.traversal import iter_contract_routes


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorHandler:
    error: type[Exception]
    handler: ExceptionHandler

    def __post_init__(self) -> None:
        error = _handled_exception(self.error)
        if not callable(self.handler):
            raise FeatureConfigurationError(
                f"ErrorHandler handler for {error.__qualname__} must be callable"
            )


def declared_errors(
    values: Sequence[AnyError | ErrorHandler], *, owner: str
) -> tuple[AnyError | ErrorHandler, ...]:
    raw_values: object = values
    if isinstance(raw_values, str) or not isinstance(raw_values, Sequence):
        raise FeatureConfigurationError(
            f"{owner} errors must be a sequence of Error or ErrorHandler instances"
        )
    handlers = tuple(value for value in values if isinstance(value, ErrorHandler))
    declarations = [value for value in values if not isinstance(value, ErrorHandler)]
    try:
        errors = normalize_raises(declarations, parameter=f"{owner} errors")
    except ErrorConfigurationError as error:
        raise FeatureConfigurationError(str(error)) from error
    return (*errors, *handlers)


def error_handlers(
    values: Sequence[AnyError | ErrorHandler], *, owner: str
) -> Mapping[type[Exception], ExceptionHandler]:
    handlers: dict[type[Exception], ExceptionHandler] = {}
    for value in values:
        if not isinstance(value, ErrorHandler):
            continue
        if value.error in handlers:
            raise FeatureConfigurationError(
                f"{owner} errors define two handlers for {value.error.__qualname__}"
            )
        handlers[value.error] = value.handler
    return _HandlerMap(handlers)


def feature_error_registry(
    name: str,
    routers: tuple[APIRouter, ...],
    errors: Sequence[AnyError | ErrorHandler],
) -> ErrorRegistry | None:
    declared = tuple(error for error in errors if not isinstance(error, ErrorHandler))
    registries: list[tuple[str, ErrorRegistry]] = []
    if declared:
        registries.append((name, ErrorRegistry(errors=declared)))
    router_errors = collect_router_errors(routers, feature_name=name)
    if router_errors is not None:
        registries.append((name, router_errors))
    return merge_errors(tuple(registries), name=name, type_base=None)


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
        msg = (
            f"error registries from features {feature_names} are incompatible: {error}"
        )
        raise FeatureConfigurationError(msg) from error


def _handled_exception(error: object) -> type[Exception]:
    if not isinstance(error, type) or not issubclass(error, Exception):
        raise FeatureConfigurationError(
            "ErrorHandler error must be an Exception subclass"
        )
    return error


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
