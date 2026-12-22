from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import ClassVar

import pytest
from dishka import Provider, Scope, provide
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.types import Lifespan

from fastapi_canon import (
    Bundle,
    Composition,
    ErrorHandler,
    Feature,
    Inject,
    Router,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    Installer,
    Integration,
    IntegrationContext,
    ProviderContext,
)
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations


class NotSignedInError(Exception):
    pass


class AuthService:
    def user(self, token: str | None) -> str:
        if token is None:
            raise NotSignedInError
        return token


class AuthProvider(Provider):
    scope = Scope.APP

    @provide
    def service(self) -> AuthService:
        return AuthService()


class Clock:
    def now(self) -> str:
        return "noon"


class ClockProvider(Provider):
    scope = Scope.APP

    @provide
    def clock(self) -> Clock:
        return Clock()


class Clocks(Integration):
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        return (ClockProvider(),)

    def prepare(self, context: IntegrationContext) -> Installer | None:
        events = self.events

        def install(app: FastAPI, container: object) -> Lifespan[FastAPI]:
            app.add_api_route("/clock", lambda: "noon")
            return _recording(events, "clock")

        return Installer(install) if context.parts else None


@dataclass(frozen=True, slots=True)
class ClockMount:
    integration: ClassVar[type[Integration]] = Clocks


def test_for_test_serves_selected_features_with_application_providers() -> None:
    events: list[str] = []
    production = _production(events)

    app = production.for_test(features=["watchlist", "audit"]).build(FastAPI())
    with TestClient(app) as client:
        signed_in = client.get("/watchlist", headers={"x-user": "ada"})
        signed_out = client.get("/watchlist")
        auth_route = client.get("/auth/me", headers={"x-user": "ada"})
        events.append("requests")

    assert (signed_in.status_code, signed_in.json()) == (200, "ada")
    assert signed_out.status_code == 401
    assert auth_route.status_code == 404
    assert events == [
        "audit.start",
        "watchlist.start",
        "requests",
        "watchlist.stop",
        "audit.stop",
    ]
    with TestClient(production.build(FastAPI())) as client:
        assert client.get("/auth/me", headers={"x-user": "ada"}).json() == "ada"


def test_bundle_selection_keeps_providers_and_runs_lifespans_in_installation_order() -> (
    None
):
    events: list[str] = []
    auth, audit, watchlist, worker = _production(events).features
    kernel = Bundle(name="kernel", features=[auth, worker])
    trading = Bundle(name="trading", features=[watchlist])
    production = Composition(features=[kernel, trading, audit])
    selected = production.for_test(bundles=[trading], features=[audit])

    with TestClient(selected.build(FastAPI())) as client:
        assert client.get("/watchlist", headers={"x-user": "ada"}).json() == "ada"
        assert client.get("/auth/me", headers={"x-user": "ada"}).status_code == 404
    assert events == ["watchlist.start", "audit.start", "audit.stop", "watchlist.stop"]


def test_for_test_rejects_an_unknown_feature() -> None:
    with pytest.raises(FeatureConfigurationError, match="unknown feature 'billing'"):
        _production([]).for_test(features=["billing"])


@pytest.mark.parametrize(
    ("feature", "integrations", "expected"),
    [
        pytest.param("time", None, (200, ["clock.start", "clock.stop"]), id="selected"),
        pytest.param("time", AppIntegrations(), (404, []), id="disabled-integration"),
        pytest.param("other", None, (404, []), id="unselected"),
    ],
)
def test_for_test_mounts_only_selected_parts_of_enabled_integrations(
    feature: str,
    integrations: AppIntegrations | None,
    expected: tuple[int, list[str]],
) -> None:
    events: list[str] = []
    production = Composition(
        features=[
            Feature(
                name="time", integrations=FeatureIntegrations(custom=[ClockMount()])
            ),
            Feature(name="other"),
        ],
        integrations=AppIntegrations(custom=[Clocks(events)]),
    )
    app = production.for_test(features=[feature], integrations=integrations).build(
        FastAPI()
    )
    with TestClient(app) as client:
        status = client.get("/clock").status_code

    assert (status, events) == expected


def test_for_test_reports_a_dependency_of_an_omitted_integration_at_build() -> None:
    router = Router()

    @router.get("/time")
    async def time(clock: Inject[Clock]) -> str:
        return clock.now()

    production = Composition(
        features=[Feature(name="time", routers=[router])],
        integrations=AppIntegrations(custom=[Clocks([])]),
    )

    with pytest.raises(FeatureConfigurationError, match="Clock"):
        production.for_test(features=["time"], integrations=AppIntegrations()).build(
            FastAPI()
        )


def _production(events: list[str]) -> Composition:
    auth_router = Router(prefix="/auth")

    @auth_router.get("/me")
    async def me(request: Request, auth: Inject[AuthService]) -> str:
        return auth.user(request.headers.get("x-user"))

    watchlist_router = Router(prefix="/watchlist")

    @watchlist_router.get("")
    async def watchlist(request: Request, auth: Inject[AuthService]) -> str:
        return auth.user(request.headers.get("x-user"))

    async def not_signed_in(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": "sign in"}, status_code=401)

    return Composition(
        features=[
            Feature(
                name="auth",
                routers=[auth_router],
                providers=[AuthProvider],
                errors=[ErrorHandler(error=NotSignedInError, handler=not_signed_in)],
                lifespan=_recording(events, "auth"),
            ),
            Feature(name="audit", lifespan=_recording(events, "audit")),
            Feature(
                name="watchlist",
                routers=[watchlist_router],
                lifespan=_recording(events, "watchlist"),
            ),
            Feature(name="worker", lifespan=_recording(events, "worker")),
        ]
    )


def _recording(
    events: list[str], name: str
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        events.append(f"{name}.start")
        try:
            yield
        finally:
            events.append(f"{name}.stop")

    return lifespan
