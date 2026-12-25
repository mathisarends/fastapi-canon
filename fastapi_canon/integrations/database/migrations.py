from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from functools import partial
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import Connection, MetaData, Table, inspect
from sqlalchemy.engine.reflection import ObjectKind, ObjectScope
from sqlalchemy.ext.asyncio import AsyncEngine

from fastapi_canon.errors import ConfigurationError, MissingDependencyError

from .errors import MigrationError

if TYPE_CHECKING:
    from alembic.autogenerate.api import AutogenContext
    from alembic.config import Config
    from alembic.operations.ops import (
        DropColumnOp,
        DropTableOp,
        MigrationScript,
        OpContainer,
    )
    from alembic.runtime.environment import IncludeNameFn


@dataclass(frozen=True, slots=True)
class AlembicMigrations:
    directory: Path
    metadata: MetaData | None

    def __init__(
        self, *, directory: str | Path, metadata: MetaData | None = None
    ) -> None:
        object.__setattr__(self, "directory", Path(directory).resolve())
        object.__setattr__(self, "metadata", metadata)

    def with_metadata(self, metadata: MetaData) -> AlembicMigrations:
        return AlembicMigrations(directory=self.directory, metadata=metadata)

    def initialize(self) -> None:
        _require_alembic()
        if self.directory.exists() and any(self.directory.iterdir()):
            raise ConfigurationError("Migration directory must be empty for db init")
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "versions").mkdir(exist_ok=True)
        template = resources.files("alembic").joinpath(
            "templates/generic/script.py.mako"
        )
        (self.directory / "script.py.mako").write_text(
            template.read_text(encoding="utf-8"), encoding="utf-8"
        )
        (self.directory / "env.py").write_text(
            "from fastapi_canon.integrations.database import run_alembic_environment"
            "\n\n"
            "run_alembic_environment()\n",
            encoding="utf-8",
        )

    async def upgrade(self, engine: AsyncEngine, revision: str = "head") -> None:
        from alembic import command

        def apply(config: Config) -> None:
            command.upgrade(config, revision)
            if revision in {"head", "heads"}:
                _require_schema(
                    config.attributes["connection"], self._require_metadata()
                )

        await self._run(engine, apply)

    async def downgrade(self, engine: AsyncEngine, revision: str) -> None:
        from alembic import command

        await self._run(engine, lambda config: command.downgrade(config, revision))

    async def revision(
        self,
        engine: AsyncEngine,
        *,
        message: str,
        autogenerate: bool = False,
        allow_drop_tables: Collection[str] = (),
        allow_drop_columns: Collection[str] = (),
        rev_id: str | None = None,
    ) -> None:
        from alembic import command

        if isinstance(allow_drop_tables, str) or isinstance(allow_drop_columns, str):
            raise TypeError(
                "Pass allow_drop_tables and allow_drop_columns as collections of "
                "names, e.g. ['notes'] and ['users.nickname']"
            )
        guard = partial(
            _reject_drops,
            tables=frozenset(allow_drop_tables),
            columns=frozenset(allow_drop_columns),
        )
        await self._run(
            engine,
            lambda config: command.revision(
                config,
                message=message,
                autogenerate=autogenerate,
                rev_id=rev_id,
                process_revision_directives=guard if autogenerate else None,
            ),
        )

    async def check(self, engine: AsyncEngine) -> None:
        from alembic import command

        await self._run(engine, command.check)

    async def require_current(self, engine: AsyncEngine) -> None:
        _require_alembic()
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        scripts = ScriptDirectory.from_config(self._config())
        expected = set(scripts.get_heads())
        if not expected:
            raise MigrationError("No migrations found; create an initial revision")
        async with engine.connect() as connection:
            actual = await connection.run_sync(
                lambda sync: set(MigrationContext.configure(sync).get_current_heads())
            )
            if actual != expected:
                unknown = actual - {item.revision for item in scripts.walk_revisions()}
                raise MigrationError(
                    f"Database is at {_revisions(actual)}, head is "
                    f"{_revisions(expected)}. "
                    + (
                        f"This code does not know {_revisions(unknown)}; deploy a "
                        "version that contains it"
                        if unknown
                        else "Migrations are pending; run fastapi-canon db upgrade "
                        "head before starting the application"
                    )
                )
            await connection.run_sync(_require_schema, self._require_metadata())

    async def _run(
        self, engine: AsyncEngine, operation: Callable[[Config], object]
    ) -> None:
        config = self._config()
        async with engine.connect() as connection:
            sqlite = connection.dialect.name == "sqlite"
            if sqlite:
                await connection.run_sync(_set_sqlite_foreign_keys, "OFF")
            try:
                async with connection.begin():
                    await connection.run_sync(_run_operation, config, operation)
                    if sqlite:
                        violations = await connection.exec_driver_sql(
                            "PRAGMA foreign_key_check"
                        )
                        if violations.first() is not None:
                            raise MigrationError(
                                "Migration left invalid SQLite foreign keys"
                            )
            finally:
                if sqlite:
                    await connection.run_sync(_set_sqlite_foreign_keys, "ON")

    def _config(self) -> Config:
        _require_alembic()
        from alembic.config import Config

        config = Config(stdout=sys.stdout)
        config.set_main_option(
            "script_location", str(self.directory).replace("%", "%%")
        )
        config.attributes["target_metadata"] = self._require_metadata()
        return config

    def _require_metadata(self) -> MetaData:
        if self.metadata is None:
            raise MigrationError(
                "These migrations have no metadata; pass metadata= or use the "
                "application whose features contribute tables"
            )
        return self.metadata


def run_alembic_environment() -> None:
    from alembic import context

    connection = context.config.attributes.get("connection")
    if not isinstance(connection, Connection):
        raise MigrationError("Run this environment with fastapi-canon db")
    metadata = context.config.attributes["target_metadata"]
    include_name = _named_schema_filter(
        metadata, connection.dialect.default_schema_name
    )
    context.configure(
        connection=connection,
        target_metadata=metadata,
        include_schemas=include_name is not None,
        include_name=include_name,
        render_as_batch=True,
        compare_type=True,
        render_item=_render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def _render_item(kind: str, item: object, context: AutogenContext) -> Literal[False]:
    if kind == "type" and type(item).__module__ == "sqlmodel.sql.sqltypes":
        context.imports.add("import sqlmodel.sql.sqltypes")
    return False


def _revisions(revisions: set[str]) -> str:
    return ", ".join(sorted(revisions)) or "base"


def _reject_drops(
    context: object,
    revision: object,
    directives: list[MigrationScript],
    *,
    tables: frozenset[str],
    columns: frozenset[str],
) -> None:
    del context, revision
    from alembic.operations.ops import DropColumnOp

    dropped_tables: set[str] = set()
    dropped_columns: set[str] = set()
    for script in directives:
        for upgrade in script.upgrade_ops_list:
            for operation in _drops(upgrade):
                table = _qualified(operation.schema, operation.table_name)
                match operation:
                    case DropColumnOp(column_name=column):
                        dropped_columns.add(f"{table}.{_identifier(column)}")
                    case _:
                        dropped_tables.add(table)
    if dropped_tables - tables:
        raise MigrationError(
            "Autogenerate would drop unapproved tables: "
            + ", ".join(sorted(dropped_tables - tables))
            + ". Check schema_features or pass --allow-drop-table TABLE for each "
            "intentional removal (Python: allow_drop_tables=[...])."
        )
    if dropped_columns - columns:
        raise MigrationError(
            "Autogenerate would drop unapproved columns: "
            + ", ".join(sorted(dropped_columns - columns))
            + ". Keep them in AlembicMigrations(metadata=...) or pass "
            "--allow-drop-column TABLE.COLUMN for each intentional removal "
            "(Python: allow_drop_columns=[...])."
        )


def _drops(container: OpContainer) -> Iterator[DropTableOp | DropColumnOp]:
    from alembic.operations.ops import DropColumnOp, DropTableOp, OpContainer

    for operation in container.ops:
        match operation:
            case DropTableOp() | DropColumnOp():
                yield operation
            case OpContainer():
                yield from _drops(operation)


def _qualified(schema: str | None, table_name: str) -> str:
    name = _identifier(table_name)
    return f"{_identifier(schema)}.{name}" if schema else name


def _identifier(name: str) -> str:
    if "." in name or '"' in name:
        return '"' + name.replace('"', '""') + '"'
    return name


def _require_alembic() -> None:
    try:
        import alembic  # noqa: F401 - validate the optional runtime before side effects
    except ImportError as error:
        raise MissingDependencyError(
            "Install fastapi-canon[migrations] for Alembic support"
        ) from error


def _named_schema_filter(
    metadata: MetaData, default_schema: str | None
) -> IncludeNameFn | None:
    schemas = {
        None if table.schema == default_schema else table.schema
        for table in metadata.tables.values()
    }
    if schemas <= {None}:
        return None

    def include_name(name: str | None, type_: str, _parent_names: object) -> bool:
        return type_ != "schema" or name in schemas

    return include_name


def _run_operation(
    connection: Connection, config: Config, operation: Callable[[Config], object]
) -> None:
    config.attributes["connection"] = connection
    operation(config)


def _set_sqlite_foreign_keys(
    connection: Connection, state: Literal["ON", "OFF"]
) -> None:
    dbapi_connection = connection.connection.dbapi_connection
    if dbapi_connection is None:
        raise MigrationError("SQLite migration connection is closed")
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA foreign_keys={state}")
    finally:
        cursor.close()


def _require_schema(connection: Connection, metadata: MetaData) -> None:
    inspector = inspect(connection)
    by_schema: dict[str | None, list[Table]] = {}
    for table in metadata.tables.values():
        by_schema.setdefault(table.schema, []).append(table)
    missing = []
    for schema, tables in by_schema.items():
        names = [table.name for table in tables]
        columns = inspector.get_multi_columns(
            schema=schema,
            filter_names=names,
            kind=ObjectKind.ANY,
            scope=ObjectScope.ANY,
        )
        for table in tables:
            reflected = columns.get((schema, table.name))
            if reflected is None:
                missing.append(f"table {table.fullname}")
                continue
            actual = {column["name"] for column in reflected}
            missing.extend(
                f"column {table.fullname}.{column.name}"
                for column in table.columns
                if column.name not in actual
            )
    if missing:
        raise MigrationError(
            "Database schema is incomplete: "
            + ", ".join(sorted(missing))
            + ". Add a forward repair migration; do not stamp or rewrite migration "
            "history."
        )
