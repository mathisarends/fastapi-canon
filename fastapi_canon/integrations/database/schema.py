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
    convention = tables[0][1].metadata.naming_convention
    composed = MetaData(naming_convention=convention)
    owners: dict[str, str] = {}
    for feature, table in tables:
        if table.key in owners:
            raise IntegrationError(
                "canon.database.E001",
                f"Table {table.key!r} is contributed by features "
                f"{owners[table.key]!r} and {feature!r}",
                "Declare each table in exactly one feature.",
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
    if metadata is None:
        return DatabaseSchema(composed, owners)
    _check_migrated(composed, owners, metadata)
    return DatabaseSchema(metadata, owners)


def _check_migrated(
    composed: MetaData, owners: Mapping[str, str], metadata: MetaData
) -> None:
    if metadata.naming_convention != composed.naming_convention:
        raise IntegrationError(
            "canon.database.E001",
            "AlembicMigrations(metadata=...) and the feature tables use different "
            "SQLAlchemy naming conventions",
            "Create metadata= with the naming_convention of the feature tables.",
        )
    for key, table in composed.tables.items():
        migrated = metadata.tables.get(key)
        if migrated is None:
            missing = [f"table {key}"]
        else:
            names = {column.name for column in migrated.columns}
            missing = [
                f"column {key}.{column.name}"
                for column in table.columns
                if column.name not in names
            ]
        if missing:
            raise IntegrationError(
                "canon.database.E001",
                f"Feature {owners[key]!r} contributes {', '.join(missing)}, "
                "missing from AlembicMigrations(metadata=...)",
                "Declare the full schema in metadata=, or remove metadata= to "
                "migrate the feature tables only.",
            )


def _check_membership(runtime: Parts[Table], declared: Parts[Table]) -> None:
    if not declared:
        raise IntegrationError(
            "canon.database.E001",
            "schema_features contributes no tables",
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
