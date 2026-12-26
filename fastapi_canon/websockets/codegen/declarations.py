from __future__ import annotations

from itertools import chain
from typing import Any

from .ir import (
    AliasDecl,
    Declaration,
    EnumDecl,
    EnumLiteralType,
    EnumMember,
    FieldDecl,
    ModelDecl,
    additional_properties,
    member_name,
    named_types,
    type_expression,
)


def schema_declarations(
    schemas: dict[str, Any],
    discriminator_fields: dict[str, EnumLiteralType],
) -> tuple[Declaration, ...]:
    declarations: list[Declaration] = []
    aliases: list[Declaration] = []
    for name, schema in schemas.items():
        if "enum" in schema:
            declarations.append(_enum_declaration(name, schema))
        elif schema.get("type") == "object":
            declarations.append(_model(name, schema, discriminator_fields))
        else:
            aliases.append(AliasDecl(name, type_expression(schema)))
    return (*declarations, *aliases)


def discriminator_declarations(
    schemas: dict[str, Any],
) -> tuple[tuple[EnumDecl, ...], dict[str, EnumLiteralType]]:
    enums: list[EnumDecl] = []
    fields: dict[str, EnumLiteralType] = {}
    for alias_name, schema in schemas.items():
        discriminator = schema.get("discriminator")
        if not discriminator or discriminator.get("propertyName") != "type":
            continue
        enum_name = f"{alias_name}Type"
        members: list[EnumMember] = []
        for value, reference in discriminator["mapping"].items():
            member = member_name(value)
            members.append(EnumMember(member, value))
            fields[reference.rsplit("/", 1)[-1]] = EnumLiteralType(enum_name, member)
        enums.append(EnumDecl(enum_name, tuple(members)))
    return tuple(enums), fields


def reachable_declarations(
    declarations: tuple[Declaration, ...],
    roots: set[str],
) -> tuple[Declaration, ...]:
    by_name = {declaration.name: declaration for declaration in declarations}
    keep: set[str] = set()
    pending = [name for name in roots if name in by_name]
    while pending:
        name = pending.pop()
        if name in keep:
            continue
        keep.add(name)
        pending.extend(
            dependency
            for dependency in _dependencies(by_name[name])
            if dependency in by_name and dependency not in keep
        )
    return tuple(
        declaration for declaration in declarations if declaration.name in keep
    )


def _enum_declaration(name: str, schema: dict[str, Any]) -> EnumDecl:
    values = schema["enum"]
    members = tuple(EnumMember(member_name(value), value) for value in values)
    integral = all(isinstance(value, int) for value in values)
    return EnumDecl(name, members, integral=integral)


def _model(
    name: str,
    schema: dict[str, Any],
    discriminator_fields: dict[str, EnumLiteralType],
) -> ModelDecl:
    required = set(schema.get("required", ()))
    discriminator = discriminator_fields.get(name)
    fields = tuple(
        _field(
            field_name,
            field_schema,
            required=field_name in required,
            discriminator=discriminator,
        )
        for field_name, field_schema in _type_field_first(schema.get("properties", {}))
    )
    return ModelDecl(
        name,
        fields,
        closed=schema.get("additionalProperties") is False,
        problem=schema.get("x-canon-problem") is True,
        additional_properties=additional_properties(schema),
    )


def _field(
    name: str,
    schema: dict[str, Any],
    *,
    required: bool,
    discriminator: EnumLiteralType | None,
) -> FieldDecl:
    if discriminator is not None and name == "type":
        return FieldDecl(name, discriminator, required=True, has_default=True)
    if "default" in schema:
        return FieldDecl(
            name,
            type_expression(schema),
            required=required,
            default=schema["default"],
            has_default=True,
        )
    return FieldDecl(name, type_expression(schema), required=required)


def _type_field_first(properties: dict[str, Any]) -> list[tuple[str, Any]]:
    return sorted(properties.items(), key=lambda item: item[0] != "type")


def _dependencies(declaration: Declaration) -> set[str]:
    match declaration:
        case ModelDecl():
            dependencies = set(
                chain.from_iterable(
                    named_types(model_field.type) for model_field in declaration.fields
                )
            )
            if declaration.additional_properties is not None:
                dependencies.update(named_types(declaration.additional_properties))
            return dependencies
        case AliasDecl():
            return named_types(declaration.target)
        case _:
            return set()
