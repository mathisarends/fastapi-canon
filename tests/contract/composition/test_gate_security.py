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
