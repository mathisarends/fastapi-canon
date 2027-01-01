from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from fastapi_canon import Application, Error, ErrorOptions, Feature, Router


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
router = Router(namespace="reports", prefix="/reports")


async def rejected(status: int) -> None:
    if status == 404:
        raise ReportMissing
    raise HTTPException(status, "no")


@router.post("", http_statuses=[404, 413])
async def upload() -> int:
    return 1


@router.get(
    "/{status}",
    dependencies=[Depends(rejected)],
    raises=[report_missing],
    http_statuses=[401, 403],
)
async def get(status: int) -> int:
    return status


@router.sse.get(
    "/{status}/events",
    dependencies=[Depends(rejected)],
    raises=[report_missing],
    http_statuses=[401, 403],
)
async def events(status: int) -> AsyncIterator[int]:
    yield status


app = Application(
    features=[Feature(name="reports", routers=[router])],
    errors=ErrorOptions(type_base="https://api.example.com/problems"),
).build(FastAPI())
