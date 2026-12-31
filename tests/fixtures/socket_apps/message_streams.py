from collections.abc import AsyncIterator
from typing import Literal

from dishka import Provider, Scope
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Application,
    Feature,
    Inject,
    Router,
)


class JobStarted(BaseModel):
    type: Literal["job.started"] = "job.started"
    job_id: str


class JobFinished(BaseModel):
    type: Literal["job.finished"] = "job.finished"
    job_id: str
    succeeded: bool


type JobUpdate = JobStarted | JobFinished

jobs = Router(namespace="jobs")


class JobEvents:
    async def subscribe(self) -> AsyncIterator[JobUpdate]:
        yield JobStarted(job_id="job-42")


@jobs.ws.stream(
    name="changed",
    summary="Publish job lifecycle changes.",
)
async def job_changes(events: Inject[JobEvents]) -> AsyncIterator[JobUpdate]:
    async for event in events.subscribe():
        yield event


providers = Provider()
providers.provide(JobEvents, scope=Scope.APP)
app = Application(
    features=[Feature(name="jobs", routers=[jobs], providers=[providers])]
).build(FastAPI(title="Jobs"))
