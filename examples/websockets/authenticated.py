import time
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi_canon import (
    APIRouter,
    Composition,
    Error,
    Feature,
    Inject,
    authenticated,
    gate,
)
from fastapi_canon.integrations.websockets import (
    RpcConnectionExpiry,
    WebSocketChannel,
    WebSocketPolicy,
)
from starlette.requests import HTTPConnection


@dataclass(frozen=True)
class Login:
    user: str
    expires_at: float


class Unauthenticated(Exception):
    pass


class ForbiddenOrigin(Exception):
    pass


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


@gate(denied=Error(ForbiddenOrigin, status=403, code="forbidden_origin"))
def trusted_origin(connection: HTTPConnection) -> bool:
    return connection.headers.get("origin") == "https://app.example.test"


@authenticated(error=Error(Unauthenticated, status=401, code="login_required"))
async def signed_in(connection: HTTPConnection, sessions: Inject[Sessions]) -> Login:
    login = sessions.values.get(connection.cookies.get("session", ""))
    if login is None or login.expires_at <= time.time():
        raise Unauthenticated("Session is missing or expired")
    return login


async def session_expiry(login: Inject[Login]) -> RpcConnectionExpiry:
    return RpcConnectionExpiry(login.expires_at)


def create_app() -> FastAPI:
    router = APIRouter(
        requires=[trusted_origin, signed_in],
        websocket_policy=WebSocketPolicy(context=session_expiry),
    )
    channel = WebSocketChannel(namespace="account")

    @channel.method()
    async def whoami(identity: Inject[RequestIdentity]) -> str:
        return identity.login.user

    router.include_channel(channel, path="/rpc")
    feature = Feature(name="account", routers=[router], providers=[Dependencies])
    return Composition(features=(feature,)).build(FastAPI())


app = create_app()
