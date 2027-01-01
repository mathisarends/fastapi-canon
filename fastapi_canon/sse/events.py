from dataclasses import dataclass

from fastapi import HTTPException, Request

from fastapi_canon.routing import Resume, valid_cursor


@dataclass(frozen=True, slots=True, kw_only=True)
class Event[T]:
    data: T
    event: str | None = None
    id: str | None = None


def read_resume(request: Request) -> Resume:
    after = request.headers.get("Last-Event-ID")
    if after is not None and not valid_cursor(after):
        raise HTTPException(422, "Invalid Last-Event-ID")
    return Resume(after)
