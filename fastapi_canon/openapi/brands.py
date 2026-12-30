import sys
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import Field, fields, is_dataclass
from types import NoneType, UnionType
from typing import (
    Annotated,
    Any,
    NamedTuple,
    NewType,
    TypeAliasType,
    TypeVar,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)
from uuid import UUID

from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import AliasChoices, BaseModel, RootModel
from pydantic.fields import FieldInfo

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_contract_routes, route_node

_declarations: ContextVar[dict[str, NewType]] = ContextVar("brand_declarations")


@contextmanager
def brand_scope() -> Iterator[None]:
    token = _declarations.set({})
    try:
        yield
    finally:
        _declarations.reset(token)


class BrandWarning(UserWarning):
    pass


def export_brands(app: FastAPI, document: dict[str, Any]) -> None:
    annotate = _AnnotateOperation(document.get("components", {}).get("schemas", {}))
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        if (
            not isinstance(getattr(route, "original_route", route), APIRoute)
            or not route.include_in_schema
        ):
            continue
        item = document.get("paths", {}).get(path, {})
        for method in route.methods:
            if operation := item.get(method.lower()):
                annotate(route, operation)


class _SchemaUse(NamedTuple):
    reference: str
    declaration: type | TypeAliasType
    output: bool


class _AnnotateOperation:
    def __init__(self, schemas: dict[str, Any]) -> None:
        self._brands = AnnotateBrands(schemas)

    def __call__(self, route: APIRoute, operation: dict[str, Any]) -> None:
        parameters = {
            (p.get("in"), p.get("name")): p.get("schema")
            for p in operation.get("parameters", [])
        }
        graph = route_node(route)
        assert graph is not None
        for location, name, annotation in graph.parameter_types():
            self._brands(annotation, parameters.get((location, name)), output=False)
        if route.body_field:
            self._content(
                route.body_field.field_info.annotation,
                operation.get("requestBody", {}),
                output=False,
            )
        responses = operation.get("responses", {})
        fields = {
            str(code).upper(): field for code, field in route.response_fields.items()
        }
        if route.response_field:
            fields[str(route.status_code or 200)] = route.response_field
        for code, field in fields.items():
            response = responses.get("default" if code == "DEFAULT" else code, {})
            self._content(field.field_info.annotation, response, output=True)

    def _content(
        self, annotation: Any, message: dict[str, Any], *, output: bool
    ) -> None:
        for media in message.get("content", {}).values():
            self._brands(annotation, media.get("schema"), output=output)


class AnnotateBrands:
    def __init__(self, schemas: dict[str, Any]) -> None:
        self._schemas = schemas
        self._visited: set[_SchemaUse] = set()
        self._declarations = _declarations.get({})

    def __call__(self, annotation: Any, schema: Any, *, output: bool) -> None:
        if not isinstance(schema, dict):
            return
        origin = get_origin(annotation)
        args = get_args(annotation)
        declaration = annotation if origin is None else origin
        if origin is Annotated:
            self(args[0], schema, output=output)
        elif origin in (UnionType, Union):
            self._union(args, schema, output=output)
        elif isinstance(annotation, NewType):
            self._scalar(annotation, schema)
        elif isinstance(annotation, TypeAliasType) or _record_type(declaration):
            self._named(declaration, schema, output=output, arguments=args)
        elif args and "items" in schema:
            self(args[0], schema["items"], output=output)
        elif len(args) == 2 and "additionalProperties" in schema:
            _unsupported(args[0], "dictionary keys")
            self(args[1], schema["additionalProperties"], output=output)
        elif args and "prefixItems" in schema:
            for arg, child in zip(args, schema["prefixItems"], strict=False):
                self(arg, child, output=output)

    def _union(
        self, args: tuple[Any, ...], schema: dict[str, Any], *, output: bool
    ) -> None:
        choices = schema.get("anyOf", schema.get("oneOf", []))
        variants = [
            choice
            for choice in choices
            if isinstance(choice, dict) and choice.get("type") != "null"
        ]
        members = [arg for arg in args if arg is not NoneType]
        if len(variants) != len(members):
            for member in members:
                _unsupported(member, "collapsed unions")
            return
        for member, variant in zip(members, variants, strict=True):
            self(member, variant, output=output)

    def _named(
        self,
        declaration: type | TypeAliasType,
        schema: dict[str, Any],
        *,
        output: bool,
        arguments: tuple[Any, ...],
    ) -> None:
        if ref := schema.get("$ref"):
            use = _SchemaUse(ref, declaration, output)
            if use in self._visited:
                return
            self._visited.add(use)
            schema = self._schemas.get(ref.rsplit("/", 1)[-1], {})
        if isinstance(declaration, TypeAliasType):
            self(declaration.__value__, schema, output=output)
            return
        if issubclass(declaration, RootModel):
            self(declaration.model_fields["root"].annotation, schema, output=output)
            return
        properties = schema.get("properties", {})
        parameters = getattr(declaration, "__parameters__", ())
        bindings = dict(zip(parameters, arguments, strict=False))
        for name, field in _fields(declaration):
            alias = field.serialization_alias if output else field.validation_alias
            if isinstance(alias, AliasChoices):
                alias = next(
                    (key for key in alias.choices if isinstance(key, str)), None
                )
            key = alias if isinstance(alias, str) and alias in properties else name
            self(
                _specialize(field.annotation, bindings),
                properties.get(key),
                output=output,
            )

    def _scalar(self, declaration: NewType, schema: dict[str, Any]) -> None:
        base = declaration.__supertype__
        if base not in (int, str, UUID):
            return
        if schema.get("type") != ("integer" if base is int else "string"):
            _unsupported(declaration, "custom wire types")
            return
        name = declaration.__name__
        if self._declarations.setdefault(name, declaration) is not declaration:
            raise ConfigurationError(
                f"Distinct NewType declarations share the name {name!r}"
            )
        if schema.setdefault("x-canon-brand", name) != name:
            raise ConfigurationError(f"Conflicting x-canon-brand for {name!r}")


def _specialize(annotation: Any, bindings: dict[TypeVar, Any]) -> Any:
    if not bindings:
        return annotation
    if isinstance(annotation, TypeVar):
        return bindings.get(annotation, annotation)
    if get_origin(annotation) is not None and (
        parameters := getattr(annotation, "__parameters__", ())
    ):
        return annotation[tuple(bindings.get(param, param) for param in parameters)]
    return annotation


def _record_type(annotation: Any) -> bool:
    return isinstance(annotation, type) and (
        issubclass(annotation, BaseModel) or is_dataclass(annotation)
    )


def _fields(declaration: type) -> Iterator[tuple[str, FieldInfo]]:
    if issubclass(declaration, BaseModel):
        yield from declaration.model_fields.items()
    elif is_dataclass(declaration):
        yield from _dataclass_fields(declaration)


def _dataclass_fields(declaration: type[Any]) -> Iterator[tuple[str, FieldInfo]]:
    if model_fields := getattr(declaration, "__pydantic_fields__", None):
        yield from model_fields.items()
        return
    pending = set(fields(declaration))
    for owner in reversed(declaration.__mro__):
        if not is_dataclass(owner):
            continue
        own = [field for field in fields(owner) if field in pending]
        if own:
            pending.difference_update(own)
            yield from _declared_fields(owner, own)


def _declared_fields(
    owner: type, declared: list[Field[Any]]
) -> Iterator[tuple[str, FieldInfo]]:
    def holder() -> None: ...

    holder.__annotations__ = {field.name: field.type for field in declared}
    hints = get_type_hints(
        holder,
        globalns=getattr(sys.modules.get(owner.__module__), "__dict__", {}),
        localns={
            owner.__name__: owner,
            **{p.__name__: p for p in getattr(owner, "__parameters__", ())},
        },
        include_extras=True,
    )
    for field in declared:
        default = field.default if isinstance(field.default, FieldInfo) else field
        yield field.name, FieldInfo.from_annotated_attribute(hints[field.name], default)


def _unsupported(annotation: Any, position: str) -> None:
    if isinstance(annotation, NewType) and annotation.__supertype__ in (int, str, UUID):
        warnings.warn(
            f"Cannot preserve {annotation.__name__} in {position}. "
            "Use a separate ID field.",
            BrandWarning,
            stacklevel=2,
        )
    for arg in get_args(annotation):
        _unsupported(arg, position)
