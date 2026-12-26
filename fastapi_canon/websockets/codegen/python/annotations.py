from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi_canon.codegen import python_identifier as identifier, schema_name
from fastapi_canon.websockets.codegen.ir import (
    AliasDecl,
    ConnectionVariableDecl,
    EnumLiteralType,
    FieldDecl,
    ListType,
    LiteralType,
    MapType,
    NamedType,
    ParamDecl,
    Primitive,
    PrimitiveType,
    TypeExpr,
    UnionType,
)
from fastapi_canon.websockets.codegen.options import PythonClientOptions

from .naming import discriminator_field, model_field_name
from .source import Imports, literal, runtime_module


def field_line(field: FieldDecl, imports: Imports) -> str:
    annotation = type_annotation(field.type, imports)
    name = model_field_name(field.name)
    options = [] if name == field.name else [f"alias={literal(field.name)}"]
    default = "None"
    if isinstance(field.type, EnumLiteralType):
        default = f"{schema_name(field.type.enum)}.{field.type.member}"
    elif field.default is not None:
        default = literal(field.default)
        if not _accepts_json(field.type):
            imports.add("typing", "Any", "cast")
            default = f"cast(Any, {default})"
            options.insert(0, "validate_default=True")
    elif field.required and not field.has_default:
        default = ""
    elif not _allows_none(field.type):
        annotation = _union((annotation, "None"))
    if options:
        imports.add("pydantic", "Field")
        default = f"Field({', '.join(filter(None, (default, *options)))})"
    if not default:
        return f"    {name}: {annotation}"
    assignment = f"    {name}: {annotation} = {default}"
    if len(assignment) <= 88:
        return assignment
    return f"    {name}: {annotation} = (\n        {default}\n    )"


def type_alias(declaration: AliasDecl, imports: Imports) -> str:
    prefix = f"type {schema_name(declaration.name)} = "
    annotation = type_annotation(declaration.target, imports)
    if len(prefix + annotation) <= 88:
        return prefix + annotation
    target = declaration.target
    if isinstance(target, UnionType):
        members = "\n    | ".join(
            type_annotation(item, imports) for item in target.members
        )
        if target.discriminator is not None:
            return (
                f"{prefix}Annotated[\n    {members},\n"
                f"    {discriminator_field(target.discriminator)},\n]"
            )
        return f"{prefix}(\n    {members}\n)"
    return prefix + annotation


def parameter_annotation(
    parameter: Any,
    imports: Imports,
    options: PythonClientOptions,
    *,
    optional: bool,
) -> str:
    annotation = type_annotation(parameter.type, imports)
    if parameter.required and not optional:
        return annotation
    imports.add(runtime_module(options), "UNSET", "UnsetType")
    return f"{_union((annotation, 'UnsetType'))} = UNSET"


def input_parameter(
    parameter: ConnectionVariableDecl | ParamDecl, imports: Imports
) -> str:
    annotation = type_annotation(parameter.type, imports)
    default = "" if parameter.required else " | None = None"
    return f"{identifier(parameter.name)}: {annotation}{default}"


def type_annotation(expression: TypeExpr, imports: Imports) -> str:  # noqa: PLR0911 -- one branch per schema form
    match expression:
        case PrimitiveType():
            return _primitive_annotation(expression.primitive, imports)
        case NamedType():
            return imports.model(expression.name)
        case LiteralType():
            imports.add("typing", "Literal")
            return f"Literal[{literal(expression.value)}]"
        case EnumLiteralType():
            imports.add("typing", "Literal")
            return f"Literal[{schema_name(expression.enum)}.{expression.member}]"
        case ListType():
            return f"list[{type_annotation(expression.item, imports)}]"
        case MapType():
            return f"dict[str, {type_annotation(expression.value, imports)}]"
    union = _union(
        tuple(type_annotation(member, imports) for member in expression.members)
    )
    if expression.discriminator is None:
        return union
    imports.add("typing", "Annotated")
    imports.add("pydantic", "Field")
    return f"Annotated[{union}, {discriminator_field(expression.discriminator)}]"


def _primitive_annotation(primitive: Primitive, imports: Imports) -> str:
    if primitive is Primitive.UUID:
        imports.add("uuid", "UUID")
        return "UUID"
    if primitive is Primitive.DATETIME:
        imports.add("datetime", "datetime")
        return "datetime"
    if primitive is Primitive.ANY:
        imports.add("typing", "Any")
        return "Any"
    return {
        Primitive.STRING: "str",
        Primitive.INTEGER: "int",
        Primitive.NUMBER: "float",
        Primitive.BOOLEAN: "bool",
        Primitive.NULL: "None",
    }[primitive]


def _accepts_json(expression: TypeExpr) -> bool:
    match expression:
        case PrimitiveType():
            return expression.primitive not in {Primitive.UUID, Primitive.DATETIME}
        case LiteralType():
            return True
        case ListType():
            return _accepts_json(expression.item)
        case MapType():
            return _accepts_json(expression.value)
        case UnionType():
            return all(map(_accepts_json, expression.members))
        case _:
            return False


def _allows_none(expression: TypeExpr) -> bool:
    match expression:
        case PrimitiveType():
            return expression.primitive is Primitive.NULL
        case UnionType():
            return any(_allows_none(member) for member in expression.members)
        case _:
            return False


def _union(items: Iterable[str]) -> str:
    return " | ".join(dict.fromkeys(items))
