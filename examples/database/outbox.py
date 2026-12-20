import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from dishka import Provider, Scope, provide
from httpx import ASGITransport, AsyncClient
from sqlalchemy import (
    URL,
    Column,
    Integer,
    MetaData,
    Table,
    Uuid,
    delete,
    insert,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from examples.database.projects import (
    DeleteProject,
    ProjectDeleted,
    ProjectEvents,
    Projects,
    create_app,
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


async def _main(root: Path) -> None:
    storage_id = uuid4()
    folder = root / storage_id.hex
    folder.mkdir()
    (folder / "video.mp4").touch()
    (folder / "screenshot.png").touch()

    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(root / "projects.db"))
    )
    try:
        sessions = async_sessionmaker(engine)
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
            await connection.execute(
                insert(projects).values(id=1, storage_id=storage_id)
            )

        app = create_app(ProjectServices(sessions))
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://example"
            ) as client,
        ):
            response = await client.delete("/projects/1")
            response.raise_for_status()
        print("Files after the request", len(list(folder.iterdir())))

        async with next_deletion(sessions) as event:
            if event is not None:
                await asyncio.to_thread(_remove_artifacts, root / event.storage_id.hex)
        print("Artifacts removed", not folder.exists())
    finally:
        await engine.dispose()


def _remove_artifacts(folder: Path) -> None:
    for artifact in folder.glob("*"):
        artifact.unlink(missing_ok=True)
    with suppress(FileNotFoundError):
        folder.rmdir()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(_main(Path(directory)))
