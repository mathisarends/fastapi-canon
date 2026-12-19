from collections.abc import AsyncIterator
from enum import StrEnum

from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import APIRouter, Composition, Error, Feature, Inject, authenticated


class Notes(StrEnum):
    READ = "notes:read"
    DELETE = "notes:remove"


class Streams(StrEnum):
    WATCH = "notes:watch"


class Account(BaseModel):
    permissions: list[Notes]


class Accounts(Provider):
    @provide(scope=Scope.REQUEST)
    def account(self) -> Account:
        return Account(permissions=[Notes.READ])


class LoginRequired(Exception):
    pass


signed_in = authenticated(
    Account,
    error=Error(LoginRequired, status=401, code="login_required"),
    permissions=lambda account: account.permissions,
)
router = APIRouter()


@router.get("/me", operation_id="accounts.me", requires=signed_in)
async def me(account: Inject[Account]) -> Account:
    return account


@router.delete(
    "/notes", operation_id="notes.delete", requires=signed_in.permission(Notes.DELETE)
)
async def delete() -> bool:
    return True


@router.get(
    "/events",
    operation_id="notes.events",
    requires=signed_in.permission(Streams.WATCH),
    response_class=EventSourceResponse,
)
async def events() -> AsyncIterator[int]:
    yield 1


app = Composition(
    features=[Feature(name="notes", routers=[router], providers=[Accounts])]
).build(FastAPI())
