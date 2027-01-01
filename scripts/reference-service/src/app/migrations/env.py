import asyncio
from typing import Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.features.tasks.infrastructure.models import TaskModel
from app.settings import DatabaseSettings

target_metadata = TaskModel.metadata
url = make_url(DatabaseSettings().url)
if url.drivername == "sqlite":
    url = url.set(drivername="sqlite+aiosqlite")
elif url.drivername == "postgresql":
    url = url.set(drivername="postgresql+asyncpg")


def _render_item(kind: str, item: object, autogen: AutogenContext) -> Literal[False]:
    if kind == "type" and type(item).__module__ == "sqlmodel.sql.sqltypes":
        autogen.imports.add("import sqlmodel.sql.sqltypes")
    return False


def _run_migrations(connection: Connection | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        render_item=_render_item,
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
