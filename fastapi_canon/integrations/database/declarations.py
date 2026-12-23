from collections.abc import Sequence

from sqlalchemy import (
    CheckConstraint,
    Column,
    Constraint,
    Dialect,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    Table,
    UniqueConstraint,
)
from sqlalchemy.exc import CompileError, NoReferenceError


def missing_declarations(
    table: Table, migrated: Table | None, *, dialect: Dialect
) -> Sequence[str]:
    if migrated is None:
        return (f"table {table.key}",)
    return sorted(_declarations(table, dialect) - _declarations(migrated, dialect))


def _declarations(table: Table, dialect: Dialect) -> set[str]:
    declared = {_column(table, column, dialect) for column in table.columns}
    declared.update(_index(table, index) for index in table.indexes)
    declared.update(
        _constraint(table, constraint)
        for constraint in table.constraints
        if not isinstance(constraint, PrimaryKeyConstraint) or constraint.columns
    )
    return declared


def _column(table: Table, column: Column[object], dialect: Dialect) -> str:
    try:
        type_name = column.type.compile(dialect=dialect)
    except CompileError:
        type_name = repr(column.type)
    if isinstance(column.type, Enum):
        type_name += f" ({', '.join(column.type.enums)})"
    nullability = "NULL" if column.nullable else "NOT NULL"
    return f"column {table.key}.{column.name} {type_name} {nullability}"


def _index(table: Table, index: Index) -> str:
    kind = "unique index" if index.unique else "index"
    expressions = ", ".join(str(expression) for expression in index.expressions)
    return f"{kind} {index.name} on {table.key} ({expressions}){_options(index)}"


def _constraint(table: Table, constraint: Constraint) -> str:
    match constraint:
        case ForeignKeyConstraint():
            kind = "foreign key"
            targets = ", ".join(_target(key) for key in constraint.elements)
            rules = {
                "ON DELETE": constraint.ondelete,
                "ON UPDATE": constraint.onupdate,
                "MATCH": constraint.match,
            }
            detail = f"({', '.join(constraint.column_keys)}) to {targets}" + "".join(
                f" {rule} {value}" for rule, value in rules.items() if value is not None
            )
        case CheckConstraint():
            kind = "check constraint"
            detail = f"({constraint.sqltext})"
        case PrimaryKeyConstraint() | UniqueConstraint():
            kind = (
                "primary key"
                if isinstance(constraint, PrimaryKeyConstraint)
                else "unique constraint"
            )
            columns = ", ".join(column.name for column in constraint.columns)
            detail = f"({columns})"
        case _:
            kind = type(constraint).__name__
            detail = ""
    name = f" {constraint.name}" if isinstance(constraint.name, str) else ""
    timing = "".join(
        f" {label}={value}"
        for label, value in (
            ("deferrable", constraint.deferrable),
            ("initially", constraint.initially),
        )
        if value is not None
    )
    return f"{kind}{name} on {table.key} {detail}{timing}{_options(constraint)}"


def _target(key: ForeignKey) -> str:
    try:
        return f"{key.column.table.key}.{key.column.name}"
    except NoReferenceError:
        return str(key.target_fullname)


def _options(item: Index | Constraint) -> str:
    return "".join(f" {name}={value}" for name, value in item.dialect_kwargs.items())
