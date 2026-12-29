from collections.abc import AsyncIterator
from typing import Literal

from dishka import Provider, Scope
from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    Inject,
    Router,
    WebSocket,
    export_contracts,
    public,
)


class JobStarted(BaseModel):
    type: Literal["job.started"] = "job.started"
    job_id: str


class JobFinished(BaseModel):
    type: Literal["job.finished"] = "job.finished"
    job_id: str
    succeeded: bool


type JobUpdate = JobStarted | JobFinished

jobs = Router(requires=public, namespace="jobs")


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
app = Composition(
    websocket=WebSocket(requires=public),
    features=[Feature(name="jobs", routers=[jobs], providers=[providers])],
).build(FastAPI(title="Jobs"))


def main() -> None:
    contract = export_contracts(app, kinds=("openrpc",)).openrpc
    assert contract is not None
    for stream in contract["x-canon-streams"]:
        print(f"Stream: {stream['name']}")


if __name__ == "__main__":
    main()
