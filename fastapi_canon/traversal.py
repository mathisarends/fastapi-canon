from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, NamedTuple

from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_flat_params  # noqa: TID251 -- FastAPI has no public API for its dependency graph
from fastapi.routing import iter_route_contexts
from pydantic import JsonValue, TypeAdapter
from starlette.routing import BaseRoute, Mount

from .errors import ConfigurationError


def iter_contract_routes(
    routes: Sequence[BaseRoute], *, prefix: str = "", include_mounts: bool = True
) -> Iterator[tuple[str, Any]]:
    contexts: Iterable[Any] = iter_route_contexts(routes)
    for route in contexts:
        original = getattr(route, "original_route", route)
        if isinstance(original, Mount):
            if include_mounts:
                yield from iter_contract_routes(
                    route.routes, prefix=prefix + route.path
                )
            continue
        path = getattr(route, "path_format", None) or getattr(route, "path", None)
        if path is not None:
            yield prefix + path, route


def iter_contract_mounts(
    routes: Sequence[BaseRoute],
) -> Iterator[tuple[str, Any]]:
    contexts: Iterable[Any] = iter_route_contexts(routes)
    for route in contexts:
        original = getattr(route, "original_route", route)
        if isinstance(original, Mount):
            yield route.path, original.app


@dataclass(frozen=True, slots=True)
class QueryInput:
    schema: Mapping[str, JsonValue]
    required: bool
    annotation: Any = field(compare=False)


def iter_path_types(dependant: Dependant) -> Iterator[tuple[str, Any]]:
    for item in iter_dependants(dependant):
        for parameter in item.path_params:
            yield parameter.alias, parameter.field_info.rebuild_annotation()


class ParameterType(NamedTuple):
    location: str
    name: str
    annotation: Any


def iter_parameter_types(dependant: Dependant) -> Iterator[ParameterType]:
    for item in iter_dependants(dependant):
        for location, fields in (
            ("path", item.path_params),
            ("query", item.query_params),
            ("header", item.header_params),
            ("cookie", item.cookie_params),
        ):
            for parent in fields:
                if not getattr(parent.field_info, "include_in_schema", True):
                    continue
                for parameter in get_flat_params(Dependant(query_params=[parent])):
                    name = parameter.validation_alias or parameter.alias
                    if (
                        location == "header"
                        and name == parameter.name
                        and getattr(parent.field_info, "convert_underscores", True)
                    ):
                        name = name.replace("_", "-")
                    yield ParameterType(location, name, parameter.field_info.annotation)


def query_inputs(*dependants: Dependant) -> dict[str, QueryInput]:
    declared = Dependant()
    for dependant in chain.from_iterable(map(iter_dependants, dependants)):
        declared.query_params.extend(
            parameter
            for parameter in dependant.query_params
            if getattr(parameter.field_info, "include_in_schema", True)
        )
    inputs: dict[str, QueryInput] = {}
    for parameter in get_flat_params(declared):
        info = parameter.field_info
        if not getattr(info, "include_in_schema", True):
            continue
        annotation = info.rebuild_annotation()
        adapter = TypeAdapter[Any](annotation)
        document = adapter.json_schema()
        schema: dict[str, JsonValue] = _inlined(document, document.get("$defs", {}))
        default = info.get_default()
        required = info.is_required() or default is ...
        if not required and default is not None:
            schema["default"] = adapter.dump_python(default, mode="json")
        declaration = QueryInput(schema, required, annotation)
        if inputs.setdefault(parameter.alias, declaration) != declaration:
            raise ConfigurationError(f"Ambiguous query input {parameter.alias!r}")
    return inputs


def iter_dependants(
    dependant: Dependant, *, skip: Container[object] = ()
) -> Iterator[Dependant]:
    if dependant.call in skip:
        return
    yield dependant
    for child in dependant.dependencies:
        yield from iter_dependants(child, skip=skip)


def _inlined(value: Any, definitions: dict[str, Any]) -> Any:
    match value:
        case {"$ref": str() as reference, **keywords}:
            target = definitions[reference.removeprefix("#/$defs/")]
            return {**_inlined(target, definitions), **_inlined(keywords, definitions)}
        case dict():
            return {
                key: _inlined(item, definitions)
                for key, item in value.items()
                if key != "$defs"
            }
        case list():
            return [_inlined(item, definitions) for item in value]
    return value
