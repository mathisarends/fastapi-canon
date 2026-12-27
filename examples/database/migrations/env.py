import asyncio

from alembic import context
from sqlalchemy import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from examples.database.config import database_url
from examples.database.schema import DatabaseSchema

target_metadata = DatabaseSchema.metadata
url = make_url(database_url)
if url.drivername == "sqlite":
    url = url.set(drivername="sqlite+aiosqlite")
elif url.drivername == "postgresql":
    url = url.set(drivername="postgresql+asyncpg")


def _run_migrations(connection: Connection | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        render_as_batch=url.get_backend_name() == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    _run_migrations()
else:
    asyncio.run(_run_online())
