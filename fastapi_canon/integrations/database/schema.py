from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import ForeignKeyConstraint, MetaData, Table
from sqlalchemy.exc import NoReferenceError

from fastapi_canon.integration import IntegrationError, Parts


@dataclass(frozen=True, slots=True)
class DatabaseSchema:
    metadata: MetaData
    owners: Mapping[str, str]


def compose_schema(
    tables: Parts[Table],
    *,
    declared: Parts[Table] | None = None,
    metadata: MetaData | None = None,
) -> DatabaseSchema | None:
    if declared is not None:
        _check_membership(tables, declared)
        tables = declared
    if not tables:
        return DatabaseSchema(metadata, {}) if metadata is not None else None
    if metadata is not None:
        raise IntegrationError(
            "canon.database.E001",
            "AlembicMigrations declares metadata=, but features "
            f"{', '.join(repr(feature) for feature, _ in tables)} contribute Tables",
            "Declare tables in one place: remove metadata= or the feature Tables.",
        )
    convention = tables[0][1].metadata.naming_convention
    composed = MetaData(naming_convention=convention)
    owners: dict[str, str] = {}
    for feature, table in tables:
        if table.key in owners:
            raise IntegrationError(
                "canon.database.E001",
                f"Table {table.key!r} is contributed by features "
                f"{owners[table.key]!r} and {feature!r}",
                "Keep each table in the Tables of exactly one feature.",
            )
        if table.metadata.naming_convention != convention:
            raise IntegrationError(
                "canon.database.E001",
                f"Feature {feature!r} and {tables[0][0]!r} use different "
                "SQLAlchemy naming conventions",
                "Give every contributed model the same MetaData naming_convention.",
            )
        owners[table.key] = feature
        table.to_metadata(
            composed,
            referred_schema_fn=lambda _table, _schema, constraint, declared: (
                _referred_schema(constraint, declared)
            ),
        )
    for table in composed.tables.values():
        for key in sorted(table.foreign_keys, key=lambda fk: fk.target_fullname):
            try:
                _ = key.column
            except NoReferenceError as error:
                raise IntegrationError(
                    "canon.database.E001",
                    f"Feature {owners[table.key]!r}: {key.parent} references "
                    f"{key.target_fullname!r}, missing from the composed schema",
                    "Check the target column and include its owning feature "
                    "in the composition or Database(schema_features=...).",
                ) from error
    return DatabaseSchema(composed, owners)


def _check_membership(runtime: Parts[Table], declared: Parts[Table]) -> None:
    if not declared:
        raise IntegrationError(
            "canon.database.E001",
            "schema_features contributes no Tables",
            "Include the features that own the database tables.",
        )
    available = set(declared)
    for feature, table in runtime:
        if (feature, table) not in available:
            raise IntegrationError(
                "canon.database.E001",
                f"Feature {feature!r} contributes table {table.key!r} "
                "outside the declared schema",
                "Include the same owning feature and table in schema_features.",
            )
        available.remove((feature, table))


def _referred_schema(
    constraint: ForeignKeyConstraint,
    declared: str | None,
) -> str | None:
    try:
        return constraint.referred_table.schema
    except NoReferenceError:
        return declared
