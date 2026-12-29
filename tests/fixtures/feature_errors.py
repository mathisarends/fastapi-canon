from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI
from fastapi.sse import EventSourceResponse

from fastapi_canon import Composition, Feature, Router, public
from fastapi_canon.error import NotFound


class Missing(Exception):
    pass


missing = NotFound(Missing)
router = Router(requires=public, namespace="jobs")


async def lookup() -> None:
    raise Missing


@router.get("/jobs")
async def read() -> int:
    return 1


@router.get("/events", response_class=EventSourceResponse)
async def events() -> AsyncIterator[int]:
    yield 1


def create_app() -> FastAPI:
    feature = Feature(name="jobs", routers=[router], raises=[missing])
    return Composition(features=[feature]).build(
        FastAPI(dependencies=[Depends(lookup)])
    )
