import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest
from dishka import Scope
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy import URL, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fastapi_canon import Application, Feature
from fastapi_canon.integrations.database import Database
from tests.fixtures.database.outbox import (
    ProjectServices,
    metadata,
    next_deletion,
    projects,
)
from tests.fixtures.database.projects import DeleteProject, ProjectDeleted, create_app


@pytest.fixture
async def project_sessions(
    database: Database,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with database.open_engine() as engine:
        async with asyncio.timeout(10), engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
            await connection.execute(
                insert(projects).values(id=1, storage_id=UUID(int=7))
            )
        yield async_sessionmaker(engine)


async def test_failed_scope_rolls_back_deletion_and_cleanup(
    project_sessions: async_sessionmaker[AsyncSession],
) -> None:
    services = ProjectServices(project_sessions)
    app = Application(features=[Feature(name="projects", providers=[services])])
    async with asyncio.timeout(10), app.container() as container:
        with pytest.raises(RuntimeError, match="abort"):
            async with container(scope=Scope.REQUEST) as request:
                remove = await request.get(DeleteProject)
                assert await remove(1)
                raise RuntimeError("abort")
        async with project_sessions() as session:
            assert await session.scalar(select(projects.c.storage_id)) == UUID(int=7)
        async with next_deletion(project_sessions) as event:
            assert event is None


async def test_http_cleanup_remains_pending_until_acknowledged(
    project_sessions: async_sessionmaker[AsyncSession],
) -> None:
    app = create_app(ProjectServices(project_sessions))
    async with asyncio.timeout(10):
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            deleted = await client.delete("/projects/1")
            repeated = await client.delete("/projects/1")
            assert deleted.json() is True and repeated.json() is False
        async with project_sessions() as session:
            assert await session.scalar(select(projects.c.id)) is None
        with pytest.raises(OSError, match="storage unavailable"):
            async with next_deletion(project_sessions) as event:
                assert event == ProjectDeleted(UUID(int=7))
                raise OSError("storage unavailable")
        async with next_deletion(project_sessions) as retry:
            assert retry == ProjectDeleted(UUID(int=7))
        async with next_deletion(project_sessions) as empty:
            assert empty is None


async def test_websocket_commits_cleanup_before_disconnect(tmp_path: Path) -> None:
    database = Database(
        url=URL.create("sqlite", database=str(tmp_path / "websocket.db"))
    )
    async with asyncio.timeout(10), database.open_engine() as engine:
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
            await connection.execute(
                insert(projects).values(id=1, storage_id=UUID(int=8))
            )
        sessions = async_sessionmaker(engine)
        app = create_app(ProjectServices(sessions))
        with TestClient(app) as client, client.websocket_connect("/ws") as socket:
            socket.send_json(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "projects.remove",
                    "params": {"project_id": 1},
                }
            )
            reply = await asyncio.to_thread(socket.receive_json)
            assert reply["result"] is True
            async with next_deletion(sessions) as event:
                assert event == ProjectDeleted(UUID(int=8))
