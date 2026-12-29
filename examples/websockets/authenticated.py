import time
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from fastapi import FastAPI
from starlette.requests import HTTPConnection

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    authenticated,
    gate,
    public,
)


@dataclass(frozen=True)
class Login:
    user: str
    expires_at: float


class Unauthenticated(Exception):
    pass


class ForbiddenOrigin(Exception):
    pass


ORIGINS = frozenset({"https://app.example.test"})


class Sessions:
    def __init__(self) -> None:
        # Demo only: replace this store with the application's session service.
        self.values = {"demo": Login("ada", time.time() + 3600)}


@dataclass
class RequestIdentity:
    login: Login


class Dependencies(Provider):
    sessions = provide(Sessions, scope=Scope.APP)

    @provide(scope=Scope.REQUEST)
    def identity(self, login: Login) -> RequestIdentity:
        return RequestIdentity(login)


@gate(denied=Error(error=ForbiddenOrigin, status=403, code="forbidden_origin"))
def trusted_origin(connection: HTTPConnection) -> bool:
    return connection.headers.get("origin") in ORIGINS


@authenticated(
    denied=Error(error=Unauthenticated, status=401, code="login_required"),
    expires_at=lambda login: login.expires_at,
)
async def signed_in(connection: HTTPConnection, sessions: Inject[Sessions]) -> Login:
    login = sessions.values.get(connection.cookies.get("session", ""))
    if login is None or login.expires_at <= time.time():
        raise Unauthenticated("Session is missing or expired")
    return login


account = Router(
    namespace="account",
    websocket=WebSocket("/ws", requires=[trusted_origin, signed_in]),
)


@account.ws.method(requires=public)
async def whoami(identity: Inject[RequestIdentity]) -> str:
    return identity.login.user


def create_app() -> FastAPI:
    feature = Feature(name="account", routers=[account], providers=[Dependencies])
    return Composition(features=(feature,)).build(FastAPI())


app = create_app()
