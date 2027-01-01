from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastapi_canon import (
    ApiKeyHeader,
    Application,
    Bearer,
    CookieAuth,
    Feature,
    Inject,
    Router,
    WebSocket,
    Worker,
    authenticated,
    export_contracts,
    gate,
    ref,
)
from fastapi_canon.error import Unauthenticated
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError


class LoginRequired(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Names:
    cookie: str
    header: str


@dataclass(frozen=True, slots=True)
class User:
    name: str


names = ref(Names)
denied = Unauthenticated(LoginRequired)


@authenticated(denied=denied)
def session(token: Annotated[str, CookieAuth(names.cookie)]) -> User:
    if token != "session":
        raise LoginRequired
    return User("alice")


type ClientKey = Annotated[str, ApiKeyHeader(names.header)]


@authenticated(denied=denied)
def client(key: ClientKey) -> User:
    if key != "access":
        raise LoginRequired
    return User("service")


def _provider(config: Names, calls: list[Names]) -> Provider:
    provider = Provider(scope=Scope.APP)

    def load() -> Names:
        calls.append(config)
        return config

    provider.provide(load)
    return provider


def _composition(*providers: Provider) -> Application:
    router = Router(websocket=WebSocket("/ws"))

    @router.get("/me", requires=session)
    async def me(user: Inject[User], config: Inject[Names]) -> str:
        return f"{user.name}:{config.cookie}"

    @router.get("/service", requires=client)
    async def service(user: Inject[User]) -> str:
        return user.name

    @router.ws.method(requires=session)
    async def read(user: Inject[User]) -> str:
        return user.name

    feature = Feature(name="accounts", routers=[router], providers=providers)
    return Application(features=[feature])


def test_credentials_use_one_settings_instance_per_app() -> None:
    calls: list[Names] = []
    first = Names("session_id", "X-Client")
    second = Names("other_id", "X-Other")
    base = _composition(_provider(first, calls))
    assert not base.check(FastAPI()).issues
    assert not calls
    app = base.build(FastAPI())
    other = base.override(_provider(second, calls)).build(FastAPI())
    assert calls == [first, second]
    for target, config, wrong, cookie, header in (
        (app, first, second, "SessionId", "XClient"),
        (other, second, first, "OtherId", "XOther"),
    ):
        target.openapi_schema = None
        schema = export_contracts(target).openapi
        assert schema is not None
        for path, location, name, scheme in (
            ("/me", "cookie", config.cookie, cookie),
            ("/service", "header", config.header, header),
        ):
            operation = schema["paths"][path]["get"]
            assert not operation.get("parameters")
            assert "401" in operation["responses"]
            assert operation["security"] == [{scheme: []}]
            assert schema["components"]["securitySchemes"][scheme] == {
                "type": "apiKey",
                "in": location,
                "name": name,
            }
        with TestClient(target) as http:
            assert (
                http.get(
                    "/me", headers={"cookie": f"{wrong.cookie}=session"}
                ).status_code
                == 401
            )
            assert (
                http.get("/me", headers={"cookie": f"{config.cookie}=session"}).json()
                == f"alice:{config.cookie}"
            )
            assert (
                http.get("/service", headers={wrong.header: "access"}).status_code
                == 401
            )
            assert http.get("/service", headers={config.header: ""}).status_code == 401
            assert (
                http.get("/service", headers={config.header.lower(): "access"}).json()
                == "service"
            )
            with http.websocket_connect(
                "/ws", headers={"cookie": f"{config.cookie}=session"}
            ) as socket:
                socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
                assert socket.receive_json()["result"] == "alice"
    assert calls == [first, second]


def test_literal_credentials_in_alternatives_only_read_the_selected_branch() -> None:
    @gate()
    def no() -> bool:
        return False

    @authenticated(denied=denied)
    def cookie(value: Annotated[str, CookieAuth("sid")]) -> User:
        return User("browser")

    @authenticated(denied=denied)
    def api(value: Annotated[str, ApiKeyHeader("X-Key")]) -> User:
        if value != "access":
            raise LoginRequired
        return User("api")

    router = Router()

    @router.get("/", requires=(no & cookie) | api)
    async def me(user: Inject[User]) -> str:
        return user.name

    app = Application(features=[Feature(name="me", routers=[router])]).build(FastAPI())
    doc = app.openapi()
    schemes = doc["components"]["securitySchemes"]
    assert {s["name"] for s in schemes.values()} == {"sid", "X-Key"}
    assert len(doc["paths"]["/"]["get"]["security"]) == 2
    with TestClient(app) as http:
        assert http.get("/", headers={"X-Key": "access"}).json() == "api"
        assert http.get("/").status_code == 401


def test_references_require_synchronous_app_settings() -> None:
    async def load() -> Names:
        pytest.fail("asynchronous provider must not run")

    provider = Provider(scope=Scope.APP)
    provider.provide(load)
    with pytest.raises(FeatureConfigurationError, match="synchronous APP provider"):
        _composition(provider).build(FastAPI())
    with pytest.raises(FeatureConfigurationError, match=r"Names.*APP provider"):
        _composition().build(FastAPI())


def test_credentials_check_keyword_only_dependencies_of_decorators() -> None:
    async def prefix() -> str:
        pytest.fail("validation must not resolve the prefix")

    def decorate(config: Names, *, prefix: str) -> Names:
        return Names(prefix + config.cookie, config.header)

    provider = _provider(Names("sid", "X-Key"), [])
    provider.provide(prefix)
    provider.decorate(decorate)

    with pytest.raises(FeatureConfigurationError, match="synchronous APP provider"):
        _composition(provider).build(FastAPI())


def test_worker_ignores_credentials_on_routes_it_does_not_serve() -> None:
    calls: list[Names] = []
    provider = _provider(Names("sid", "X-Key"), calls)
    router = Router()

    @router.get("/", requires=session)
    async def me() -> str:
        return "ok"

    feature = Feature(name="accounts", routers=[router], providers=[provider])
    worker = Worker("jobs", features=[feature])
    assert not worker.check().issues
    worker.build()
    assert not calls


def test_websocket_only_settings_and_denial() -> None:
    router = Router(websocket=WebSocket("/ws"))

    @router.ws.method(requires=client)
    async def read(user: Inject[User]) -> str:
        return user.name

    provider = _provider(Names("sid", "X-Key"), [])
    feature = Feature(name="socket", routers=[router], providers=[provider])
    app = Application(features=[feature]).build(FastAPI())
    with TestClient(app) as http:
        with http.websocket_connect("/ws") as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            problem = socket.receive_json()["error"]["data"]["problem"]
            assert problem["code"] == "login_required"
        with http.websocket_connect("/ws", headers={"X-Key": "access"}) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            assert socket.receive_json()["result"] == "service"


def test_invalid_names_are_rejected_without_exposing_values() -> None:
    with pytest.raises(ConfigurationError, match=r"Names\.cookie") as failure:
        _composition(_provider(Names("invalid value", "X-Key"), [])).build(FastAPI())
    assert "invalid value" not in str(failure.value)


@pytest.mark.parametrize("name", ["", "two words", "a/b", "invalid!"])
def test_invalid_openapi_scheme_names_are_rejected(name: str) -> None:
    with pytest.raises(ConfigurationError, match="scheme_name"):
        CookieAuth("sid", scheme_name=name)


def test_openapi_metadata_cannot_reference_settings() -> None:
    with pytest.raises(ConfigurationError, match="scheme_name"):
        ApiKeyHeader("X-Key", scheme_name=names.header)
    with pytest.raises(ConfigurationError, match="description"):
        Bearer(description=names.cookie)


def test_credential_declaration_requires_a_single_string() -> None:
    with pytest.raises(ConfigurationError, match="Annotated"):

        @authenticated(denied=denied)
        def wrong(value: Annotated[int, CookieAuth("session")]) -> User:
            return User("wrong")

    with pytest.raises(ConfigurationError, match="one credential"):

        @authenticated(denied=denied)
        def duplicate(
            cookie: Annotated[str, CookieAuth("session")],
            token: Annotated[str, Bearer()],
        ) -> User:
            return User("wrong")


def test_cookie_or_api_key_uses_the_first_present_credential() -> None:
    router = Router(websocket=WebSocket("/ws"))
    access = session | client

    @router.get("/me", requires=access)
    async def me(user: Inject[User]) -> str:
        return user.name

    @router.sse.get("/events", requires=access)
    async def events(user: Inject[User]) -> AsyncIterator[str]:
        yield user.name

    @router.ws.method(requires=access)
    async def read(user: Inject[User]) -> str:
        return user.name

    provider = _provider(Names("sid", "X-Key"), [])
    feature = Feature(name="accounts", routers=[router], providers=[provider])
    app = Application(features=[feature]).build()
    key = {"X-Key": "access"}
    with TestClient(app) as http:
        assert http.get("/me", headers=key).json() == "service"
        assert http.get("/me").status_code == 401
        assert http.get("/me", headers={"X-Key": "wrong"}).status_code == 401
        for cookie in ("sid=", "sid=expired"):
            assert http.get("/me", headers={**key, "cookie": cookie}).status_code == 401
        both = {**key, "cookie": "sid=session"}
        assert http.get("/me", headers=both).json() == "alice"
        assert "service" in http.get("/events", headers=key).text
        assert (
            http.get("/events", headers={**key, "cookie": "sid=bad"}).status_code == 401
        )
        with http.websocket_connect("/ws", headers=key) as socket:
            socket.send_json({"jsonrpc": "2.0", "id": 1, "method": "read"})
            assert socket.receive_json()["result"] == "service"


def test_bearer_fallback_skips_services_and_rejects_malformed_credentials() -> None:
    calls: list[str] = []
    provider = Provider(scope=Scope.REQUEST)

    def verify() -> int:
        calls.append("opened")
        return 1

    provider.provide(verify)

    @authenticated(denied=denied)
    def bearer(token: Annotated[str, Bearer()], verifier: Inject[int]) -> User:
        return User("bearer")

    @authenticated(denied=denied)
    def key(token: Annotated[str, ApiKeyHeader("X-Key")]) -> User:
        return User("service")

    router = Router()

    @router.get("/", requires=bearer | key)
    async def me(user: Inject[User]) -> str:
        return user.name

    feature = Feature(name="accounts", routers=[router], providers=[provider])
    with TestClient(Application(features=[feature]).build()) as http:
        headers = {"X-Key": "access"}
        assert http.get("/", headers=headers).json() == "service"
        headers["Authorization"] = "Bearer"
        assert http.get("/", headers=headers).status_code == 401
        assert not calls
        headers["Authorization"] = "Bearer ok"
        assert http.get("/", headers=headers).json() == "bearer"
        assert calls == ["opened"]


def test_nested_credentials_honor_overrides_and_propagate_verifier_failures() -> None:
    @authenticated(denied=denied)
    def bearer(token: Annotated[str, Bearer()]) -> User:
        raise LoginRequired

    router = Router()

    @router.get("/", requires=(session | bearer) | client)
    async def me(user: Inject[User]) -> str:
        return user.name

    provider = _provider(Names("sid", "X-Key"), [])
    feature = Feature(name="accounts", routers=[router], providers=[provider])
    app = Application(features=[feature])
    headers = {"X-Key": "access"}
    with TestClient(app.build()) as http:
        assert http.get("/", headers=headers).json() == "service"
        headers["Authorization"] = "Bearer rejected"
        assert http.get("/", headers=headers).status_code == 401
    with TestClient(app.override(session.returning(User("test"))).build()) as http:
        assert http.get("/").json() == "test"
