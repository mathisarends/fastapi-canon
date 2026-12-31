from dataclasses import dataclass
from typing import Annotated

import pytest
from dishka import Provider, Scope
from fastapi import Depends, FastAPI
from fastapi.security import APIKeyHeader
from fastapi.testclient import TestClient

from fastapi_canon import (
    ApiKeyHeader,
    Application,
    Bearer,
    CookieAuth,
    Feature,
    Router,
    authenticated,
    export_contracts,
    gate,
    ref,
)
from fastapi_canon.error import Unauthenticated
from fastapi_canon.errors import FeatureConfigurationError


class LoginRequired(Exception):
    pass


class Browser:
    pass


class Service:
    pass


class Device:
    pass


denied = Unauthenticated(LoginRequired)


@authenticated(denied=denied)
def browser(token: Annotated[str, CookieAuth("sid")]) -> Browser:
    return Browser()


@authenticated(denied=denied)
def service(token: Annotated[str, ApiKeyHeader("X-Key")]) -> Service:
    return Service()


@authenticated(denied=denied)
def device(token: Annotated[str, Bearer()]) -> Device:
    return Device()


@gate()
def public() -> bool:
    return True


def test_gate_security_matches_http_requirements_after_schema_rebuild() -> None:
    router = Router()

    @router.get("/both", requires=browser & service)
    async def both() -> str:
        return "ok"

    @router.get("/either", requires=browser | service)
    async def either() -> str:
        return "ok"

    @router.get("/optional", requires=public | service)
    async def optional() -> str:
        return "ok"

    private = Router(prefix="/private", requires=device)

    @private.get("/nested", requires=browser | service)
    async def nested() -> str:
        return "ok"

    feature = Feature(name="accounts", routers=[router, private])
    app = Application(prefix="/api", features=[feature]).build()
    cookie = {"Sid": []}
    key = {"XKey": []}
    bearer = {"HTTPBearer": []}
    with TestClient(app) as http:
        assert http.get("/api/optional").status_code == 200
        assert http.get("/api/both", headers={"X-Key": "abc"}).status_code == 401
        headers = {"cookie": "sid=abc", "X-Key": "abc"}
        assert http.get("/api/both", headers=headers).status_code == 200
        for _ in range(2):
            document = export_contracts(app).openapi
            assert document is not None
            paths = document["paths"]
            assert paths["/api/both"]["get"]["security"] == [cookie | key]
            assert paths["/api/either"]["get"]["security"] == [cookie, key]
            assert paths["/api/optional"]["get"]["security"] == [{}, key]
            assert paths["/api/private/nested"]["get"]["security"] == [
                bearer | cookie,
                bearer | key,
            ]
            app.openapi_schema = None


def test_missing_credentials_never_select_a_public_fallback() -> None:
    router = Router()

    @router.get("/left", requires=(browser | service) | public)
    async def left() -> str:
        return "ok"

    @router.get("/right", requires=browser | (service | public))
    async def right() -> str:
        return "ok"

    @router.get("/middle", requires=browser | public | service)
    async def middle() -> str:
        return "ok"

    @router.get("/group", requires=((browser | service) & public) | public)
    async def group() -> str:
        return "ok"

    feature = Feature(name="accounts", routers=[router])
    app = Application(features=[feature]).build()
    paths = app.openapi()["paths"]
    with TestClient(app) as http:
        for path in ("/left", "/right", "/middle", "/group"):
            assert paths[path]["get"]["security"] == [
                {"Sid": []},
                {"XKey": []},
            ]
            assert http.get(path).status_code == 401
            assert http.get(path, headers={"X-Key": "abc"}).status_code == 200
            assert http.get(path, headers={"cookie": "sid=abc"}).status_code == 200
            headers = {"cookie": "sid=", "X-Key": "abc"}
            assert http.get(path, headers=headers).status_code == 401


def test_missing_cookie_keeps_the_denial_from_the_api_key_branch() -> None:
    @gate()
    def allowed() -> bool:
        return False

    router = Router()

    @router.get("/", requires=browser | (service & allowed))
    async def read() -> str:
        return "ok"

    feature = Feature(name="accounts", routers=[router])
    with TestClient(Application(features=[feature]).build()) as http:
        assert http.get("/").status_code == 401
        assert http.get("/", headers={"X-Key": "abc"}).status_code == 403


@dataclass(frozen=True)
class AuthCookieSettings:
    access_token_name: str = "access_token"
    refresh_token_name: str = "__Host-refresh"


@pytest.mark.parametrize(
    ("scheme", "codes"), [("Sid", []), ("XKey", ["canon.contracts.E001"])]
)
def test_check_compares_explicit_schemes_without_loading_settings(
    scheme: str, codes: list[str]
) -> None:
    cookie = CookieAuth(ref(AuthCookieSettings).access_token_name, scheme_name=scheme)

    @authenticated(denied=denied)
    def signed_in(token: Annotated[str, cookie]) -> Browser:
        return Browser()

    router = Router()

    @router.get("/session", requires=signed_in)
    async def session() -> str:
        return "ok"

    @router.get("/users", requires=browser | service)
    async def users() -> str:
        return "ok"

    def load() -> AuthCookieSettings:
        pytest.fail("check() must not resolve settings")

    provider = Provider(scope=Scope.APP)
    provider.provide(load)
    feature = Feature(name="accounts", routers=[router], providers=[provider])
    report = Application(features=[feature]).check()
    assert [issue.code for issue in report.issues] == codes


def test_cookie_schemes_use_public_names_and_resolved_cookies() -> None:
    settings = ref(AuthCookieSettings)
    access = CookieAuth(settings.access_token_name, description="For signed-in users.")
    refresh = CookieAuth(
        settings.refresh_token_name,
        scheme_name="RefreshToken",
        description="Renews an access token.",
    )

    @authenticated(denied=denied)
    def signed_in(token: Annotated[str, access]) -> Browser:
        return Browser()

    @authenticated(denied=denied)
    def renew(token: Annotated[str, refresh]) -> Browser:
        return Browser()

    router = Router()

    @router.get("/users/me", requires=signed_in)
    async def me() -> str:
        return "ok"

    @router.post("/auth/refresh", requires=renew)
    async def renew_session() -> str:
        return "ok"

    def load() -> AuthCookieSettings:
        return AuthCookieSettings()

    provider = Provider(scope=Scope.APP)
    provider.provide(load)
    feature = Feature(name="accounts", routers=[router], providers=[provider])
    app = Application(features=[feature]).build()
    for _ in range(2):
        document = export_contracts(app).openapi
        assert document is not None
        paths = document["paths"]
        assert paths["/users/me"]["get"]["security"] == [{"AccessToken": []}]
        assert paths["/auth/refresh"]["post"]["security"] == [{"RefreshToken": []}]
        assert document["components"]["securitySchemes"] == {
            "AccessToken": {
                "type": "apiKey",
                "in": "cookie",
                "name": "access_token",
                "description": "For signed-in users.",
            },
            "RefreshToken": {
                "type": "apiKey",
                "in": "cookie",
                "name": "__Host-refresh",
                "description": "Renews an access token.",
            },
        }
        app.openapi_schema = None
    with TestClient(app) as http:
        assert http.get("/users/me").status_code == 401
        assert (
            http.post("/auth/refresh", headers={"cookie": "access_token=a"}).status_code
            == 401
        )
        assert (
            http.post(
                "/auth/refresh", headers={"cookie": "__Host-refresh=b"}
            ).status_code
            == 200
        )


def test_custom_schemes_in_alternatives() -> None:
    key = ApiKeyHeader("X-Key", scheme_name="ServiceKey", description="Service key.")
    bearer = Bearer(scheme_name="DeviceToken", description="Device token.")

    @authenticated(denied=denied)
    def by_key(token: Annotated[str, key]) -> Service:
        return Service()

    @authenticated(denied=denied)
    def by_token(token: Annotated[str, bearer]) -> Device:
        return Device()

    router = Router()

    @router.get("/", requires=by_key | by_token)
    async def read() -> str:
        return "ok"

    app = Application(features=[Feature(name="devices", routers=[router])]).build()
    schema = app.openapi()
    assert schema["paths"]["/"]["get"]["security"] == [
        {"ServiceKey": []},
        {"DeviceToken": []},
    ]
    assert schema["components"]["securitySchemes"] == {
        "ServiceKey": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Key",
            "description": "Service key.",
        },
        "DeviceToken": {
            "type": "http",
            "scheme": "bearer",
            "description": "Device token.",
        },
    }


def test_check_reports_colliding_default_names_before_installation() -> None:
    @authenticated(denied=denied)
    def cookie(token: Annotated[str, CookieAuth("session_id")]) -> Browser:
        return Browser()

    @authenticated(denied=denied)
    def header(token: Annotated[str, ApiKeyHeader("Session-Id")]) -> Service:
        return Service()

    router = Router()

    @router.get("/users", requires=cookie)
    async def users() -> str:
        return "ok"

    @router.get("/admin", requires=header)
    async def admin() -> str:
        return "ok"

    application = Application(features=[Feature(name="accounts", routers=[router])])
    target = FastAPI()
    routes = tuple(target.routes)
    report = application.check(target)
    assert report.has_errors
    (issue,) = report.issues
    assert issue.code == "canon.contracts.E001"
    assert "SessionId" in issue.message
    assert "scheme_name" in issue.hint
    assert ("contracts.http", "failed") in {
        (check.name, check.status) for check in report.checks
    }
    with pytest.raises(FeatureConfigurationError, match="SessionId"):
        application.build(target)
    assert tuple(target.routes) == routes
    assert target.openapi_schema is None


def test_conflicting_schemes_cannot_overwrite_a_cookie() -> None:
    @authenticated(denied=denied)
    def other(token: Annotated[str, Bearer(scheme_name="Sid")]) -> Device:
        return Device()

    router = Router()

    @router.get("/", requires=browser | other)
    async def read() -> str:
        return "ok"

    feature = Feature(name="devices", routers=[router])
    application = Application(features=[feature])
    (issue,) = application.check().issues
    assert "Sid" in issue.message
    with pytest.raises(FeatureConfigurationError, match="Sid"):
        application.build()


def test_native_security_and_cookie_alternatives_share_an_operation() -> None:
    native = APIKeyHeader(name="X-Tenant", scheme_name="Tenant")
    router = Router()

    @router.get("/", requires=browser | device)
    async def read(tenant: Annotated[str, Depends(native)]) -> str:
        return tenant

    app = Application(features=[Feature(name="tenants", routers=[router])]).build()
    schema = app.openapi()
    assert schema["components"]["securitySchemes"]["Tenant"]["name"] == "X-Tenant"
    assert schema["paths"]["/"]["get"]["security"] == [
        {"Tenant": [], "Sid": []},
        {"Tenant": [], "HTTPBearer": []},
    ]


def test_a_gate_cannot_replace_a_native_security_scheme() -> None:
    native = APIKeyHeader(name="X-Tenant", scheme_name="Sid")
    router = Router()

    @router.get("/", requires=browser)
    async def read(tenant: Annotated[str, Depends(native)]) -> str:
        return tenant

    feature = Feature(name="tenants", routers=[router])
    application = Application(features=[feature])
    (issue,) = application.check().issues
    assert "Sid" in issue.message
    with pytest.raises(FeatureConfigurationError, match="Sid"):
        application.build()
