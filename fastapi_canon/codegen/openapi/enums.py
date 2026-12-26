from dataclasses import replace
from itertools import count
from typing import NamedTuple
from unicodedata import normalize

from fastapi_canon.codegen.identifiers import (
    python_identifier,
    schema_name,
    snake_case,
)

from .document import ContractError
from .types import (
    Declaration,
    EnumAlias,
    EnumMember,
    EnumValue,
    Field,
    LiteralType,
    Object,
    Reference,
    StringEnum,
    Type,
    Union,
)


def enum_declarations(  # noqa: C901, PLR0912, PLR0915 -- one branch per schema form
    declarations: dict[str, Type],
) -> tuple[Declaration, ...]:
    candidates: list[_EnumCandidate] = []
    for name, type_ in sorted(declarations.items()):
        if not isinstance(type_, Union):
            continue
        if all(
            isinstance(member, LiteralType) and isinstance(member.value, str)
            for member in type_.members
        ):
            string_values = {
                member.value
                for member in type_.members
                if isinstance(member, LiteralType) and isinstance(member.value, str)
            }
            declarations[name] = StringEnum(members=_members(string_values))
        elif type_.discriminator:
            fields: set[_DiscriminatorField] = set()
            values: set[str] = set()
            members = _discriminator_models(type_.members, declarations)
            for member in members or ():
                model = declarations.get(member.name)
                if not isinstance(model, Object):
                    break
                field = next(
                    (
                        field
                        for field in model.fields
                        if field.name == type_.discriminator
                    ),
                    None,
                )
                if field and isinstance(field.type, Union):
                    literals = field.type.members
                elif field:
                    literals = (field.type,)
                else:
                    literals = ()
                if not literals or not all(
                    isinstance(part, LiteralType) and isinstance(part.value, str)
                    for part in literals
                ):
                    break
                assert field is not None
                fields.add(_DiscriminatorField(member.name, field.name))
                values.update(
                    part.value
                    for part in literals
                    if isinstance(part, LiteralType) and isinstance(part.value, str)
                )
            else:
                if members:
                    candidates.append(
                        _EnumCandidate(
                            name + schema_name(type_.discriminator),
                            fields,
                            values,
                        )
                    )
    while candidates:
        name, fields, values = candidates.pop(0)
        aliases = {name}
        changed = True
        while changed:
            changed = False
            for candidate in candidates[:]:
                other_name, other_fields, other_values = candidate
                if fields & other_fields:
                    candidates.remove(candidate)
                    fields |= other_fields
                    values |= other_values
                    aliases.add(other_name)
                    changed = True
        canonical = min(aliases)
        enum = StringEnum(members=_members(values))
        for alias in sorted(aliases):
            if alias in declarations and declarations[alias] != enum:
                raise ContractError(f"Enum type name collision: {alias}")
            declarations[alias] = (
                enum if alias == canonical else EnumAlias(target=canonical)
            )
        by_value = {member.value: member.name for member in enum.members}
        for model_name, field_name in fields:
            model = declarations[model_name]
            assert isinstance(model, Object)
            declarations[model_name] = replace(
                model,
                fields=tuple(
                    _enum_field(
                        field, field_name, canonical=canonical, by_value=by_value
                    )
                    for field in model.fields
                ),
            )
    for name, type_ in list(declarations.items()):
        if not isinstance(type_, Object):
            continue
        model_fields: list[Field] = []
        for field in type_.fields:
            literals = (
                field.type.members if isinstance(field.type, Union) else (field.type,)
            )
            values = {
                part.value
                for part in literals
                if isinstance(part, LiteralType) and isinstance(part.value, str)
            }
            if len(values) > 1 and len(values) == len(literals):
                enum_name = name + schema_name(field.name)
                enum = StringEnum(members=_members(values))
                if enum_name in declarations and declarations[enum_name] != enum:
                    raise ContractError(f"Enum type name collision: {enum_name}")
                declarations[enum_name] = enum
                field = replace(
                    field,
                    type=Reference(name=enum_name),
                )
            model_fields.append(field)
        declarations[name] = replace(type_, fields=tuple(model_fields))
    return tuple(
        Declaration(name=name, type=type_)
        for name, type_ in sorted(declarations.items())
    )


def _discriminator_models(
    members: tuple[Type, ...],
    declarations: dict[str, Type],
    seen: frozenset[str] = frozenset(),
) -> tuple[Reference, ...] | None:
    result: list[Reference] = []
    for member in members:
        if not isinstance(member, Reference) or member.name in seen:
            return None
        model = declarations.get(member.name)
        match model:
            case Object():
                result.append(member)
            case Union():
                nested = _discriminator_models(
                    model.members, declarations, seen | {member.name}
                )
                if nested is None:
                    return None
                result.extend(nested)
            case Reference():
                nested = _discriminator_models(
                    (model,), declarations, seen | {member.name}
                )
                if nested is None:
                    return None
                result.extend(nested)
            case _:
                return None
    return tuple(result)


def _members(values: set[str]) -> tuple[EnumMember, ...]:
    names: dict[str, str] = {}
    taken = {""}
    collisions: dict[str, str] = {}
    for value in sorted(
        values, key=lambda value: (snake_case(value) != value.lower(), value)
    ):
        name = python_identifier(value).upper() if snake_case(value) else ""
        python_name = normalize("NFKC", name)
        if python_name in taken:
            collisions[value] = python_name or "VALUE"
        else:
            taken.add(python_name)
            names[value] = name
    for value, base in collisions.items():
        name = next(
            name for index in count(1) if (name := f"{base}_{index}") not in taken
        )
        taken.add(name)
        names[value] = name
    return tuple(EnumMember(name=names[value], value=value) for value in sorted(values))


def _enum_field(
    field: Field, field_name: str, *, canonical: str, by_value: dict[str, str]
) -> Field:
    if field.name != field_name:
        return field
    return replace(field, type=_enum_literals(field.type, canonical, by_value))


def _enum_literals(type_: Type, enum: str, members: dict[str, str]) -> Type:
    if isinstance(type_, LiteralType) and isinstance(type_.value, str):
        return EnumValue(enum=enum, member=members[type_.value])
    assert isinstance(type_, Union)
    return Union(
        members=tuple(_enum_literals(part, enum, members) for part in type_.members)
    )


class _DiscriminatorField(NamedTuple):
    model: str
    field: str


class _EnumCandidate(NamedTuple):
    name: str
    fields: set[_DiscriminatorField]
    values: set[str]
