from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import Composition, Error, ErrorOptions, Feature, Router, public


class ReportMissing(Exception):
    pass


class MissingFields(BaseModel):
    retry_after: int = 3


report_missing = Error(
    error=ReportMissing,
    status=404,
    code="report_missing",
    title="Report missing",
    type="about:blank",
    extensions_model=MissingFields,
    extensions={"retry_after": 3},
)
router = Router(requires=public, namespace="reports")


async def rejected(status: int) -> None:
    if status == 404:
        raise ReportMissing
    raise HTTPException(status, "no")


@router.post("/reports", http_statuses=[404, 413])
async def upload() -> int:
    return 1


@router.get(
    "/reports/{status}",
    dependencies=[Depends(rejected)],
    raises=[report_missing],
    http_statuses=[401, 403],
)
async def get(status: int) -> int:
    return status


@router.get(
    "/reports/{status}/events",
    dependencies=[Depends(rejected)],
    response_class=EventSourceResponse,
    raises=[report_missing],
    http_statuses=[401, 403],
)
async def events(status: int) -> AsyncIterator[int]:
    yield status


app = Composition(
    features=[Feature(name="reports", routers=[router])],
    errors=ErrorOptions(type_base="https://api.example.com/problems"),
).build(FastAPI())
