from __future__ import annotations

from collections.abc import Callable, Container, Iterable, Iterator, Mapping
from contextlib import AsyncExitStack
from copy import copy
from dataclasses import dataclass, field
from inspect import Parameter
from types import SimpleNamespace
from typing import Any, NamedTuple

from fastapi import Request, WebSocket
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (  # noqa: TID251 -- FastAPI has no public API for its dependency graph
    get_dependant,
    get_flat_params,
    get_parameterless_sub_dependant,
    get_typed_signature,
    request_params_to_args,
    solve_dependencies,
)
from fastapi.params import Depends
from fastapi.types import DependencyCacheKey
from pydantic import JsonValue, SkipValidation, TypeAdapter
from starlette.requests import HTTPConnection
from starlette.routing import compile_path

from .errors import ConfigurationError

# smelt: open-mapping -- keys are the parameter names of the resolved call
type Arguments = Mapping[str, object]
type DependencyCache = dict[DependencyCacheKey, Any]


@dataclass(frozen=True, slots=True)
class QueryInput:
    schema: Mapping[str, JsonValue]
    required: bool
    annotation: Any = field(compare=False)


class ParameterType(NamedTuple):
    location: str
    name: str
    annotation: Any


class ResolvedDependencies(NamedTuple):
    arguments: Arguments
    errors: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class DependencyNode:
    _dependant: Dependant

    @property
    def call(self) -> Callable[..., Any] | None:
        return self._dependant.call

    @property
    def children(self) -> tuple[DependencyNode, ...]:
        return tuple(map(DependencyNode, self._dependant.dependencies))

    @property
    def path_names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self._dependant.path_params)

    @property
    def query_names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self._dependant.query_params)

    @property
    def body_names(self) -> tuple[str, ...]:
        return tuple(item.name for item in self._dependant.body_params)

    def walk(self, *, skip: Container[object] = ()) -> Iterator[DependencyNode]:
        if self.call in skip:
            return
        yield self
        for child in self.children:
            yield from child.walk(skip=skip)

    def path_types(self) -> Iterator[tuple[str, Any]]:
        for node in self.walk():
            for parameter in node._dependant.path_params:
                yield parameter.alias, parameter.field_info.rebuild_annotation()

    def contract_inputs(
        self, *, optional: bool, queries: frozenset[str]
    ) -> Iterator[Parameter]:
        root = self._dependant
        explicit = [*root.header_params, *root.cookie_params]
        for param in root.query_params:
            if param.name in queries:
                explicit.append(param)
                continue
            info = copy(param.field_info)
            info.metadata = [*info.metadata, SkipValidation]
            default = Parameter.empty if info.is_required() else info.default
            if optional:
                default = None
            yield Parameter(
                param.name,
                Parameter.KEYWORD_ONLY,
                annotation=info.rebuild_annotation(),
                default=default,
            )
        for param in explicit:
            info = copy(param.field_info)
            info.metadata = [*info.metadata, SkipValidation]
            if optional or info.default_factory is not None:
                info.default = None
            info.default_factory = None
            yield Parameter(
                param.name,
                Parameter.KEYWORD_ONLY,
                annotation=info.annotation,
                default=info,
            )

    def parameter_types(self) -> Iterator[ParameterType]:
        for node in self.walk():
            dependant = node._dependant
            for location, fields in (
                ("path", dependant.path_params),
                ("query", dependant.query_params),
                ("header", dependant.header_params),
                ("cookie", dependant.cookie_params),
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
                        yield ParameterType(
                            location, name, parameter.field_info.annotation
                        )

    def query_inputs(self) -> dict[str, QueryInput]:
        declared = Dependant()
        for node in self.walk():
            declared.query_params.extend(
                parameter
                for parameter in node._dependant.query_params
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

    def input_errors(
        self, connection: HTTPConnection, *, skip: Container[object] = ()
    ) -> list[Any]:
        found: list[Any] = []
        for node in self.walk(skip=skip):
            dependant = node._dependant
            for expected, received in (
                (dependant.path_params, connection.path_params),
                (dependant.query_params, connection.query_params),
                (dependant.header_params, connection.headers),
                (dependant.cookie_params, connection.cookies),
            ):
                _, errors = request_params_to_args(expected, received)
                found.extend(errors)
        return found

    async def resolve(
        self,
        connection: Request | WebSocket,
        *,
        overrides: Mapping[Callable[..., Any], Callable[..., Any]] | None = None,
        cache: DependencyCache | None = None,
    ) -> ResolvedDependencies:
        provider = connection.app
        if overrides:
            provider = SimpleNamespace(
                dependency_overrides={**overrides, **provider.dependency_overrides}
            )
        solved = await solve_dependencies(
            request=connection,
            dependant=self._dependant,
            dependency_overrides_provider=provider,
            dependency_cache=cache,
            async_exit_stack=connection.scope[_REQUEST_STACK],
            embed_body_fields=False,
        )
        return ResolvedDependencies(solved.values, tuple(solved.errors))


_REQUEST_STACK = "fastapi_inner_astack"
_FUNCTION_STACK = "fastapi_function_astack"


def call_node(call: Callable[..., Any], *, path: str) -> DependencyNode:
    _, path_format, _ = compile_path(path)
    return DependencyNode(get_dependant(path=path_format, call=call))


def dependencies_node(dependencies: Iterable[Depends], *, path: str) -> DependencyNode:
    _, path_format, _ = compile_path(path)
    root = get_dependant(path=path_format, call=_nothing)
    root.dependencies.extend(
        get_parameterless_sub_dependant(depends=dependency, path=path_format)
        for dependency in dependencies
    )
    return DependencyNode(root)


def call_parameters(call: Callable[..., Any]) -> Mapping[str, Parameter]:
    return get_typed_signature(call).parameters


def dependency_stacks(stack: AsyncExitStack) -> dict[str, AsyncExitStack]:
    return {_REQUEST_STACK: stack, _FUNCTION_STACK: stack}


def _nothing() -> None:
    return None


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
