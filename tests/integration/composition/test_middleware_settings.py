from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

import pytest
from dishka import Provider, Scope, make_async_container
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_settings import SettingsConfigDict
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope as ASGIScope, Send

from fastapi_canon import Application, Feature, Inject, Router, ref
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.settings import Settings

ORIGIN = "http://localhost:5173"


class WebSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_WEB_")

    frontend_url: str = ORIGIN
    retries: int = 3


class OtherSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_OTHER_")

    token: str


settings = ref(WebSettings)


class Recording:
    def __init__(self, app: ASGIApp, value: object, log: list[object]) -> None:
        self.app = app
        log.append(value)

    async def __call__(self, scope: ASGIScope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


class InjectedRecording(Recording):
    def __init__(
        self, app: ASGIApp, value: object, log: list[object], web: Inject[WebSettings]
    ) -> None:
        super().__init__(app, (value, web.retries), log)


@dataclass(frozen=True, slots=True)
class Backend:
    url: str


class Client:
    def __init__(self, urls: list[str]) -> None:
        self._urls = urls


def _load() -> WebSettings:
    return WebSettings()


def _load_other() -> OtherSettings:
    return OtherSettings()  # type: ignore[call-arg]  # read from the environment


def _declared(middleware: Any, *args: Any, **options: Any) -> Middleware:
    return Middleware(middleware, *args, **options)


def _provided(load: Callable[..., Any], scope: Scope = Scope.APP) -> Provider:
    provider = Provider(scope=scope)
    provider.provide(load)
    return provider


def _application(
    *middleware: Middleware, providers: Sequence[Provider] | None = None
) -> Application:
    router = Router()

    @router.get("/health")
    async def health() -> str:
        return "ok"

    sources = [_provided(_load)] if providers is None else providers
    web = Feature(name="web", routers=[router], providers=sources)
    return Application(name="probe", features=[web], middleware=middleware)


def test_cors_allows_the_referenced_origin() -> None:
    application = _application(
        Middleware(CORSMiddleware, allow_origins=[settings.frontend_url])
    )
    assert not application.check().has_errors
    with TestClient(application.build()) as client:
        response = client.get("/health", headers={"Origin": ORIGIN})
    assert response.headers["access-control-allow-origin"] == ORIGIN


def test_references_resolve_once_inside_nested_arguments() -> None:
    loaded: list[WebSettings] = []
    log: list[object] = []

    def load() -> WebSettings:
        loaded.append(WebSettings())
        return loaded[-1]

    value = {"urls": (settings.frontend_url, {settings.retries}), "fixed": [1]}
    app = _application(
        _declared(Recording, value, log=log),
        _declared(InjectedRecording, settings.frontend_url, log=log),
        providers=[_provided(load)],
    ).build()
    assert loaded == []
    with TestClient(app) as client:
        client.get("/health")
    assert log == [{"urls": (ORIGIN, {3}), "fixed": [1]}, (ORIGIN, 3)]
    assert len(loaded) == 1


def test_references_read_an_external_container() -> None:
    log: list[object] = []
    app = FastAPI()
    setup_dishka(make_async_container(_provided(_load)), app)
    entry = _declared(Recording, settings.frontend_url, log=log)
    with TestClient(_application(entry, providers=[]).build(app)):
        pass
    assert log == [ORIGIN]


def test_startup_reports_every_invalid_settings_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_WEB_RETRIES", "private-invalid")
    monkeypatch.delenv("CANON_TEST_OTHER_TOKEN", raising=False)
    app = _application(
        _declared(Recording, settings.frontend_url, log=[]),
        providers=[_provided(_load), _provided(_load_other)],
    ).build()
    with pytest.raises(FeatureConfigurationError) as error, TestClient(app):
        pass
    assert str(error.value).splitlines() == [
        "Invalid settings for WebSettings",
        "  CANON_TEST_WEB_RETRIES: int_parsing",
        "Invalid settings for OtherSettings",
        "  CANON_TEST_OTHER_TOKEN: missing",
    ]


def test_missing_field_stops_startup_and_names_the_argument() -> None:
    absent = settings.absent  # type: ignore[attr-defined]  # a missing field
    app = _application(_declared(Recording, absent, log=[])).build()
    message = r"Recording value: WebSettings\.absent is missing"
    with pytest.raises(FeatureConfigurationError, match=message), TestClient(app):
        pass


@pytest.mark.parametrize(
    ("providers", "message"),
    [
        pytest.param([], "requires an APP provider", id="no-provider"),
        pytest.param(
            [_provided(_load, Scope.REQUEST)],
            "requires a cached APP provider",
            id="request-provider",
        ),
    ],
)
def test_check_rejects_unavailable_settings(
    providers: list[Provider], message: str
) -> None:
    [issue] = (
        _application(
            Middleware(CORSMiddleware, allow_origins=[settings.frontend_url]),
            providers=providers,
        )
        .check()
        .issues
    )
    assert message in issue.message


def test_check_names_the_middleware_and_argument() -> None:
    entry = Middleware(CORSMiddleware, allow_origins=[settings.frontend_url])
    [issue] = _application(entry, providers=[]).check().issues
    assert issue.code == "canon.providers.E007"
    assert issue.message == (
        "Middleware starlette.middleware.cors.CORSMiddleware allow_origins: "
        "WebSettings.frontend_url requires an APP provider"
    )


@pytest.mark.parametrize(
    ("middleware", "message"),
    [
        pytest.param(
            _declared(Recording, settings, log=[]),
            r"Recording value cannot resolve ref\(WebSettings\)",
            id="whole-settings",
        ),
        pytest.param(
            _declared(Recording, value=Backend(settings.frontend_url), log=[]),
            r"Recording value cannot resolve WebSettings\.frontend_url",
            id="slotted-object",
        ),
        pytest.param(
            _declared(Recording, [Client([settings.frontend_url])], log=[]),
            r"Recording value cannot resolve WebSettings\.frontend_url",
            id="object-in-a-list",
        ),
        pytest.param(
            _declared(partial(Recording, value=settings.retries), log=[]),
            r"its factory cannot resolve WebSettings\.retries",
            id="partial-factory",
        ),
    ],
)
def test_application_rejects_references_it_cannot_resolve(
    middleware: Middleware, message: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        _application(middleware)


def test_selected_features_keep_the_settings_of_middleware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_WEB_RETRIES", "private-invalid")
    application = Application(
        features=[
            Feature(name="web"),
            Feature(name="configuration", providers=[_provided(_load)]),
        ],
        middleware=[_declared(Recording, settings.frontend_url, log=[])],
    )
    app = application.for_test(features=["web"]).build()
    with (
        pytest.raises(FeatureConfigurationError, match=r"^Invalid settings for Web"),
        TestClient(app),
    ):
        pass
