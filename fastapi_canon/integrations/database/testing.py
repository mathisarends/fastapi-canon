from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from anyio import CancelScope, fail_after
from sqlalchemy import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

_SCHEMA_DROP_TIMEOUT_SECONDS = 5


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
        raise RuntimeError(
            f"Timed out dropping PostgreSQL test schema {schema!r}. "
            "Close outstanding transactions and remove the schema if it remains."
        ) from error
