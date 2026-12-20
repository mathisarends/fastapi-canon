from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

from anyio import CancelScope
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema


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
            with CancelScope(shield=True):
                async with engine.begin() as connection:
                    await connection.execute(DropSchema(schema, cascade=True))
    finally:
        with CancelScope(shield=True):
            await engine.dispose()
