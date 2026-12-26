from types import NoneType, UnionType
from typing import (
    Annotated,
    Any,
    NamedTuple,
    NewType,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
)
from uuid import UUID

from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import BaseModel, RootModel

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.traversal import iter_contract_routes, iter_parameter_types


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
    declaration: type[BaseModel] | TypeAliasType
    output: bool


class _AnnotateOperation:
    def __init__(self, schemas: dict[str, Any]) -> None:
        self._schemas = schemas
        self._visited: set[_SchemaUse] = set()
        self._declarations: dict[str, NewType] = {}

    def __call__(self, route: APIRoute, operation: dict[str, Any]) -> None:
        parameters = {
            (p.get("in"), p.get("name")): p.get("schema")
            for p in operation.get("parameters", [])
        }
        for location, name, annotation in iter_parameter_types(route.dependant):
            self._visit(annotation, parameters.get((location, name)), output=False)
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
            self._visit(annotation, media.get("schema"), output=output)

    def _visit(self, annotation: Any, schema: Any, *, output: bool) -> None:
        if not isinstance(schema, dict):
            return
        origin = get_origin(annotation)
        args = get_args(annotation)
        if origin is Annotated:
            self._visit(args[0], schema, output=output)
        elif origin in (UnionType, Union):
            self._union(args, schema, output=output)
        elif isinstance(annotation, NewType):
            self._scalar(annotation, schema)
        elif isinstance(annotation, TypeAliasType) or (
            isinstance(annotation, type) and issubclass(annotation, BaseModel)
        ):
            self._named(annotation, schema, output=output)
        elif args and "items" in schema:
            self._visit(args[0], schema["items"], output=output)
        elif len(args) == 2 and "additionalProperties" in schema:
            self._visit(args[1], schema["additionalProperties"], output=output)
        elif args and "prefixItems" in schema:
            for arg, child in zip(args, schema["prefixItems"], strict=False):
                self._visit(arg, child, output=output)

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
        if len(variants) == len(members):
            for member, variant in zip(members, variants, strict=True):
                self._visit(member, variant, output=output)

    def _named(
        self,
        declaration: type[BaseModel] | TypeAliasType,
        schema: dict[str, Any],
        *,
        output: bool,
    ) -> None:
        if ref := schema.get("$ref"):
            use = _SchemaUse(ref, declaration, output)
            if use in self._visited:
                return
            self._visited.add(use)
            schema = self._schemas.get(ref.removeprefix("#/components/schemas/"), {})
        if isinstance(declaration, TypeAliasType):
            self._visit(declaration.__value__, schema, output=output)
            return
        if issubclass(declaration, RootModel):
            self._visit(
                declaration.model_fields["root"].annotation, schema, output=output
            )
            return
        properties = schema.get("properties", {})
        for name, field in declaration.model_fields.items():
            alias = field.serialization_alias if output else field.validation_alias
            key = alias if isinstance(alias, str) else name
            self._visit(field.annotation, properties.get(key), output=output)

    def _scalar(self, declaration: NewType, schema: dict[str, Any]) -> None:
        base = declaration.__supertype__
        if base not in (int, str, UUID):
            return
        if schema.get("type") != ("integer" if base is int else "string"):
            return
        name = declaration.__name__
        if self._declarations.setdefault(name, declaration) is not declaration:
            raise ConfigurationError(
                f"Distinct NewType declarations share the name {name!r}"
            )
        if schema.setdefault("x-canon-brand", name) != name:
            raise ConfigurationError(f"Conflicting x-canon-brand for {name!r}")
