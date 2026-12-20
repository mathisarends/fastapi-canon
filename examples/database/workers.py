import asyncio
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from dishka import Provider, Scope, provide
from sqlalchemy import URL, Column, MetaData, String, Table, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon import Composition, Feature, Inject, Workers
from fastapi_canon.integrations.database import Database, Outbox, Tables

_COMPLETION_TIMEOUT_SECONDS = 10
_POLL_SECONDS = 0.05


@dataclass(frozen=True, slots=True)
class RunStudy:
    study_id: str


class StudyRepository(Protocol):
    async def save(self, study_id: str) -> None:
        """Save the study in the current transaction."""


class StudyJobs(Protocol):
    async def enqueue(self, command: RunStudy) -> None:
        """Schedule the study in the same transaction as the study itself."""


@dataclass(frozen=True, slots=True)
class CreateStudy:
    studies: StudyRepository
    jobs: StudyJobs

    async def __call__(self, study_id: str) -> None:
        await self.studies.save(study_id)
        await self.jobs.enqueue(RunStudy(study_id))


metadata = MetaData()
studies = Table(
    "studies", metadata, Column("id", String, primary_key=True), Column("state", String)
)
jobs = Outbox("study_jobs", RunStudy, metadata=metadata)
workers = Workers()


class SqlStudies(StudyRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, study_id: str) -> None:
        await self._session.execute(insert(studies).values(id=study_id, state="queued"))


class SqlStudyJobs(StudyJobs):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, command: RunStudy) -> None:
        await jobs.enqueue(self._session, command)


class Services(Provider):
    scope = Scope.REQUEST
    repository = provide(SqlStudies, provides=StudyRepository)
    queue = provide(SqlStudyJobs, provides=StudyJobs)
    create = provide(CreateStudy)


@workers.consume(jobs)
async def run_study(command: RunStudy, session: Inject[AsyncSession]) -> None:
    await session.execute(
        update(studies).where(studies.c.id == command.study_id).values(state="done")
    )


async def _main(directory: Path) -> None:
    database = Database(
        url=URL.create("sqlite", database=str(directory / "studies.db"))
    )
    feature = Feature(
        name="studies",
        providers=[Services],
        workers=[workers],
        integrations=[Tables(studies, jobs.table)],
    )
    composition = Composition(features=[feature], integrations=[database])
    async with database.open_engine() as engine:
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
        async with (
            composition.container() as container,
            container(scope=Scope.REQUEST) as request,
        ):
            create = await request.get(CreateStudy)
            await create("study-1")

        async with (
            asyncio.timeout(_COMPLETION_TIMEOUT_SECONDS),
            asyncio.TaskGroup() as group,
        ):
            worker = group.create_task(composition.run_workers())
            while True:
                async with engine.connect() as connection:
                    if await connection.scalar(select(jobs.table.c.id)) is None:
                        state = await connection.scalar(select(studies.c.state))
                        print(f"study-1: {state}")
                        break
                await asyncio.sleep(_POLL_SECONDS)
            worker.cancel()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(_main(Path(directory)))
