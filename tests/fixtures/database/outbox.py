from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

from dishka import Provider, Scope, provide
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    Table,
    Uuid,
    delete,
    insert,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .projects import (
    DeleteProject,
    ProjectDeleted,
    ProjectEvents,
    Projects,
)

metadata = MetaData()
projects = Table(
    "projects",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("storage_id", Uuid, nullable=False, unique=True),
)
pending_cleanup = Table(
    "pending_cleanup", metadata, Column("storage_id", Uuid, primary_key=True)
)


class SqlProjects(Projects):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete(self, project_id: int) -> UUID | None:
        return await self._session.scalar(
            delete(projects)
            .where(projects.c.id == project_id)
            .returning(projects.c.storage_id)
        )


class SqlProjectEvents(ProjectEvents):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, event: ProjectDeleted) -> None:
        await self._session.execute(
            insert(pending_cleanup).values(storage_id=event.storage_id)
        )


class ProjectServices(Provider):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        super().__init__()
        self._sessions = sessions

    @provide(scope=Scope.REQUEST)
    async def deletion(self) -> AsyncGenerator[DeleteProject, BaseException | None]:
        async with self._sessions.begin() as session:
            error = yield DeleteProject(SqlProjects(session), SqlProjectEvents(session))
            if error is not None:
                await session.rollback()


@asynccontextmanager
async def next_deletion(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[ProjectDeleted | None]:
    async with sessions() as session:
        storage_id = await session.scalar(select(pending_cleanup.c.storage_id).limit(1))
    if storage_id is None:
        yield None
        return
    yield ProjectDeleted(storage_id)
    async with sessions.begin() as session:
        await session.execute(
            delete(pending_cleanup).where(pending_cleanup.c.storage_id == storage_id)
        )
