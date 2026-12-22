from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from string import ascii_lowercase, ascii_uppercase
from tempfile import TemporaryDirectory
from uuid import uuid4

from anyio import CancelScope, fail_after
from sqlalchemy import URL, MetaData, Table
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.schema import Sequence as SqlSequence

from fastapi_canon.integration import IntegrationError

from .errors import SchemaCleanupError
from .schema import DatabaseSchema

_SCHEMA_DROP_TIMEOUT_SECONDS = 5
_SQLITE_DEFAULT_SCHEMA = "main"
_SQLITE_IDENTIFIER_CASE = str.maketrans(ascii_uppercase, ascii_lowercase)


@dataclass(frozen=True, slots=True)
class TestSchema:
    metadata: MetaData
    flattened_schemas: frozenset[str]

    async def create(self, engine: AsyncEngine) -> None:
        if self.flattened_schemas:
            engine.update_execution_options(
                schema_translate_map=dict.fromkeys(
                    self.flattened_schemas, _SQLITE_DEFAULT_SCHEMA
                )
            )
        async with engine.begin() as connection:
            await connection.run_sync(
                self.metadata.create_all,
                checkfirst=_may_create_shared_objects(self.metadata),
            )


def prepare_test_schema(schema: DatabaseSchema, *, flatten_schemas: bool) -> TestSchema:
    tables = schema.metadata.tables.values()
    names = frozenset(table.schema for table in tables if table.schema is not None)
    if names and not flatten_schemas:
        raise IntegrationError(
            "canon.database.E001",
            "Database.for_test requires tables without explicit schema names",
            "Use unqualified tables or set flatten_schemas=True for SQLite tests.",
        )
    if flatten_schemas:
        _check_sqlite_table_names(schema)
    if not names:
        return TestSchema(schema.metadata, names)
    metadata = MetaData(naming_convention=schema.metadata.naming_convention)
    for table in tables:
        table.to_metadata(
            metadata,
            schema=_SQLITE_DEFAULT_SCHEMA,
            referred_schema_fn=lambda *_: _SQLITE_DEFAULT_SCHEMA,
        )
    return TestSchema(metadata, names)


def _may_create_shared_objects(metadata: MetaData) -> bool:
    if metadata.dispatch.before_create:
        return True
    return any(_has_schema_sequence(table) for table in metadata.tables.values())


def _has_schema_sequence(table: Table) -> bool:
    return any(
        isinstance(column.default, SqlSequence) and column.default.schema is not None
        for column in table.columns
    )


def _check_sqlite_table_names(schema: DatabaseSchema) -> None:
    seen: dict[str, str] = {}
    for table in schema.metadata.tables.values():
        name = table.name.translate(_SQLITE_IDENTIFIER_CASE)
        if name in seen:
            other_key = seen[name]
            raise IntegrationError(
                "canon.database.E001",
                f"Table {other_key!r} from feature {schema.owners[other_key]!r} "
                f"and table {table.key!r} from feature {schema.owners[table.key]!r} "
                f"both map to SQLite table {table.name!r}",
                "Use distinct table names across all selected schemas.",
            )
        seen[name] = table.key


@contextmanager
def sqlite_test_url(url: URL) -> Iterator[URL]:
    with TemporaryDirectory(prefix="canon_test_") as directory:
        yield url.set(database=str(Path(directory) / "test.db"))


@asynccontextmanager
async def postgres_test_engine(url: URL) -> AsyncGenerator[AsyncEngine]:
    schema = f"canon_test_{uuid4().hex}"
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        with CancelScope(shield=True):
            async with engine.begin() as connection:
                await connection.execute(CreateSchema(schema))
        try:
            yield engine
        finally:
            await _drop_test_schema(engine, schema)
    finally:
        with CancelScope(shield=True):
            await engine.dispose()


async def _drop_test_schema(engine: AsyncEngine, schema: str) -> None:
    try:
        with fail_after(_SCHEMA_DROP_TIMEOUT_SECONDS, shield=True):
            async with engine.begin() as connection:
                await connection.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
                await connection.execute(DropSchema(schema, cascade=True))
    except (TimeoutError, DBAPIError) as error:
        if (
            isinstance(error, DBAPIError)
            and getattr(error.orig, "sqlstate", None) != "55P03"
        ):
            raise
        raise SchemaCleanupError(
            f"Timed out dropping PostgreSQL test schema {schema!r}. "
            "Close outstanding transactions and remove the schema if it remains."
        ) from error
