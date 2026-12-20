"""Run with: uv run --with uvicorn uvicorn examples.streams.app:app."""

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from dishka import AsyncContainer, Provider, Scope, provide
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field

from fastapi_canon import (
    APIRouter,
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Inject,
    ServiceScope,
)


class AuthenticationRequired(Exception):
    pass


class RunNotFound(Exception):
    pass


class RunProgress(BaseModel):
    type: Literal["run.progress"] = "run.progress"
    step: int


class RunCompleted(BaseModel):
    type: Literal["run.completed"] = "run.completed"
    run_id: int


class RunRequest(BaseModel):
    steps: int = Field(ge=1, le=3)


type RunEvent = Annotated[RunProgress | RunCompleted, Field(discriminator="type")]


class RunService:
    async def require_existing(self, run_id: int) -> None:
        if run_id <= 0:
            raise RunNotFound

    async def events(self, run_id: int, *, steps: int = 1) -> AsyncIterator[RunEvent]:
        for step in range(1, steps + 1):
            yield RunProgress(step=step)
        yield RunCompleted(run_id=run_id)


class RunProvider(Provider):
    @provide(scope=Scope.REQUEST)
    def run_service(self) -> RunService:
        return RunService()

    @provide(scope=Scope.APP)
    def run_scope(self, container: AsyncContainer) -> ServiceScope[RunService]:
        return ServiceScope(container, RunService)


authentication_required = Error(
    error=AuthenticationRequired,
    status=401,
    code="authentication_required",
    title="Authentication required",
)
run_not_found = Error(
    error=RunNotFound,
    status=404,
    code="run_not_found",
    title="Run not found",
)


async def require_authentication(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    if authorization == "Bearer forbidden":
        raise HTTPException(status_code=403, detail="Access denied")
    if authorization != "Bearer demo":
        raise AuthenticationRequired


async def require_existing_run(run_id: int, runs: Inject[RunService]) -> None:
    await runs.require_existing(run_id)


router = APIRouter(
    prefix="/runs",
    tags=["runs"],
    raises=[authentication_required],
    dependencies=[Depends(require_authentication)],
    http_statuses=[403],
)


@router.get(
    "/{run_id}/events",
    response_class=EventSourceResponse,
    operation_id="run_events",
    raises=[run_not_found],
    dependencies=[Depends(require_existing_run)],
)
async def events(
    run_id: int, runs: Inject[ServiceScope[RunService]]
) -> AsyncIterator[RunEvent]:
    async with runs() as service:
        snapshot = [event async for event in service.events(run_id)]
    for event in snapshot:
        yield event


@router.post(
    "/{run_id}/events",
    response_class=EventSourceResponse,
    operation_id="create_run_events",
    raises=[run_not_found],
    dependencies=[Depends(require_existing_run)],
)
async def create_events(
    run_id: int, body: RunRequest, runs: Inject[ServiceScope[RunService]]
) -> AsyncIterator[RunEvent]:
    async with runs() as service:
        snapshot = [event async for event in service.events(run_id, steps=body.steps)]
    for event in snapshot:
        yield event


feature = Feature(name="runs", routers=[router], providers=[RunProvider])
composition = Composition(
    features=(feature,),
    errors=ErrorOptions(type_base="https://example.test/problems"),
)


def create_app() -> FastAPI:
    return composition.build(FastAPI())


app = create_app()
