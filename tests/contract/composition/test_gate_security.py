from typing import Annotated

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
)
from fastapi_canon.error import Unauthenticated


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
    cookie = {"CookieAuth_name_sid": []}
    key = {"ApiKeyHeader_name_X-Key": []}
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
                {"CookieAuth_name_sid": []},
                {"ApiKeyHeader_name_X-Key": []},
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
