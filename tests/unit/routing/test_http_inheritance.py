from copy import deepcopy

import pytest
from dishka import Provider, Scope, provide
from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, FastAPI, Header
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from fastapi_canon import (
    CanonResponse,
    Composition,
    Error,
    ErrorOptions,
    Feature,
    Router,
    public as public_access,
)
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError


class AuthenticationRequired(Exception):
    pass


class Forbidden(Exception):
    pass


class MissingItem(Exception):
    pass


AUTHENTICATION_REQUIRED = Error(
    error=AuthenticationRequired,
    status=401,
    code="authentication_required",
    title="Authentication required",
    headers={"WWW-Authenticate": "Bearer"},
    openapi_headers={"WWW-Authenticate": {"schema": {"type": "string"}}},
)
FORBIDDEN = Error(error=Forbidden, status=403, code="forbidden", title="Forbidden")
MISSING = Error(
    error=MissingItem, status=403, code="missing_item", title="Missing item"
)
PROBLEMS = ErrorOptions(type_base="https://example.test/problems")


async def require_user(authorization: str | None = Header(default=None)) -> None:
    if authorization != "Bearer test":
        raise AuthenticationRequired


def test_router_combines_contracts_dependencies_and_dishka_injection() -> None:
    calls: list[str] = []

    async def local_dependency() -> None:
        calls.append("local")

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        def value(self) -> str:
            return "injected"

    router = Router(
        requires=public_access,
        raises=[AUTHENTICATION_REQUIRED, FORBIDDEN],
        dependencies=[Depends(require_user), Depends(local_dependency)],
        route_class=DishkaRoute,
    )

    @router.get("/items", raises=[MISSING], response=CanonResponse.json())
    async def items(value: FromDishka[str]) -> str:
        return value

    feature = Feature(name="items", routers=[router], providers=[Services()])
    composition = Composition(features=(feature,), errors=PROBLEMS)
    app = composition.build(FastAPI())
    with TestClient(app) as client:
        response = client.get("/items")
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.json()["code"] == "authentication_required"
        assert calls == []
        assert (
            client.get("/items", headers={"Authorization": "Bearer test"}).json()
            == "injected"
        )
    assert calls == ["local"]
    responses = app.openapi()["paths"]["/items"]["get"]["responses"]
    assert set(responses) >= {"200", "401", "403"}
    assert set(
        responses["403"]["content"]["application/problem+json"]["schema"][
            "discriminator"
        ]["mapping"]
    ) == {
        "https://example.test/problems/forbidden",
        "https://example.test/problems/missing_item",
    }
    assert router.raises == (AUTHENTICATION_REQUIRED, FORBIDDEN)
    assert MISSING in tuple(feature.error_registry or ())


def test_router_factory_extends_nested_feature_routers() -> None:
    child = Router(requires=public_access)

    @child.get("/items/{item_id}", raises=[MISSING])
    async def item(item_id: int) -> int:
        if item_id == 0:
            raise MissingItem
        return item_id

    @child.get("/hidden", include_in_schema=False)
    async def hidden() -> None:
        return None

    route = child.routes[0]
    assert isinstance(route, APIRoute)
    original_responses = deepcopy(route.responses)
    parent = APIRouter()
    parent.include_router(child)
    feature = Feature(name="items", routers=[parent])
    composition = Composition(
        features=(feature,),
        router_factory=lambda: Router(
            prefix="/api",
            dependencies=[Depends(require_user)],
            raises=[AUTHENTICATION_REQUIRED, FORBIDDEN],
        ),
    )
    protected = FastAPI()
    protected.get("/health")(lambda: "ok")
    composition.build(protected)
    protected.get("/later")(lambda: "later")
    composition.build(protected)
    public = Composition(features=(feature,)).build(FastAPI())

    with TestClient(protected) as client:
        assert client.get("/api/items/1").status_code == 401
        assert client.get("/api/hidden").status_code == 401
        assert client.get("/health").status_code == 200
        assert client.get("/later").status_code == 200
        assert (
            client.get("/api/items/0", headers={"Authorization": "Bearer test"}).json()[
                "code"
            ]
            == "missing_item"
        )
    assert TestClient(public).get("/items/1").status_code == 200
    protected_schema = protected.openapi()
    responses = protected_schema["paths"]["/api/items/{item_id}"]["get"]["responses"]
    assert "401" in responses
    assert (
        len(responses["403"]["content"]["application/problem+json"]["schema"]["oneOf"])
        == 2
    )
    assert "WWW-Authenticate" in responses["401"]["headers"]
    assert "401" not in protected_schema["paths"]["/health"]["get"]["responses"]
    assert "401" not in protected_schema["paths"]["/later"]["get"]["responses"]
    assert (
        "401" not in public.openapi()["paths"]["/items/{item_id}"]["get"]["responses"]
    )
    assert "x-fastapi-canon" not in str(protected_schema)
    assert route.responses == original_responses
    assert child.dependencies == []
    assert child.raises == ()


@pytest.mark.parametrize("scope", ["router", "composition"])
def test_router_registry_collisions_are_rejected(scope: str) -> None:
    other = Error(error=Forbidden, status=403, code="other_forbidden", title="Other")
    app = FastAPI()
    original_routes = tuple(app.routes)
    expected = (
        ErrorConfigurationError if scope == "router" else FeatureConfigurationError
    )
    with pytest.raises(expected, match="exception"):
        if scope == "router":
            Router(raises=[FORBIDDEN, other])
        else:
            Composition(
                features=(Feature(name="other", raises=[other]),),
                router_factory=lambda: Router(
                    raises=[AUTHENTICATION_REQUIRED, FORBIDDEN]
                ),
            ).build(app)
    assert tuple(app.routes) == original_routes


def test_inherited_status_rejects_manual_collision_before_installation() -> None:
    router = Router(requires=public_access)
    router.get("/items", responses={401: {"description": "Manual error"}})(lambda: None)
    app = FastAPI()
    original_routes = tuple(app.routes)
    with pytest.raises(FeatureConfigurationError, match="inherits response status 401"):
        Composition(
            features=(Feature(name="items", routers=[router]),),
            router_factory=lambda: Router(raises=[AUTHENTICATION_REQUIRED, FORBIDDEN]),
        ).build(app)
    assert tuple(app.routes) == original_routes
    assert app.openapi_schema is None


def test_router_dependency_preserves_normalizers_and_deduplicates_execution() -> None:
    calls: list[str] = []

    async def prerequisite() -> None:
        calls.append("called")

    router = Router(requires=public_access, dependencies=[Depends(prerequisite)])
    router.get("/items")(lambda: None)
    app = Composition(
        features=(Feature(name="items", routers=[router]),),
        router_factory=lambda: Router(dependencies=[Depends(prerequisite)]),
    ).build(FastAPI())
    assert TestClient(app).get("/items").status_code == 200
    assert calls == ["called"]
    assert app.openapi()["paths"]["/items"]["get"]["responses"]["500"]["content"][
        "application/problem+json"
    ]["schema"] == {"$ref": "#/components/schemas/InternalServerProblem"}


def test_parent_raises_extend_included_operations() -> None:
    parent = Router(raises=[FORBIDDEN])
    child = Router(requires=public_access)
    child.get("/child", raises=[MISSING])(lambda: None)
    sibling = APIRouter()
    sibling.get("/sibling")(lambda: None)
    parent.include_router(child)
    app = Composition(
        features=(Feature(name="parent", routers=[parent, sibling]),)
    ).build(FastAPI())
    document = app.openapi()
    schema = document["paths"]["/child"]["get"]["responses"]["403"]["content"][
        "application/problem+json"
    ]["schema"]
    assert schema["oneOf"] == [
        {"$ref": "#/components/schemas/ForbiddenProblem"},
        {"$ref": "#/components/schemas/MissingItemProblem"},
    ]
    assert "callbacks" not in document["paths"]["/child"]["get"]
    assert "403" not in document["paths"]["/sibling"]["get"]["responses"]


def test_parent_raises_extend_operations_included_without_composition() -> None:
    parent = Router(raises=[FORBIDDEN])
    child = APIRouter()
    child.get("/child")(lambda: None)
    parent.include_router(child)
    app = FastAPI()
    app.include_router(parent)
    ErrorRegistry(errors=[FORBIDDEN], type_base=PROBLEMS.type_base).install(app)
    responses = app.openapi()["paths"]["/child"]["get"]["responses"]
    assert responses["403"]["content"]["application/problem+json"]["schema"] == {
        "$ref": "#/components/schemas/ForbiddenProblem"
    }


def test_inherited_422_includes_automatic_validation() -> None:
    invalid = Error(
        error=ValueError, status=422, code="invalid_input", title="Invalid input"
    )
    router = Router(requires=public_access)

    @router.get("/items/{item_id}")
    async def item(item_id: int) -> int:
        return item_id

    app = Composition(
        features=(Feature(name="items", routers=[router]),),
        router_factory=lambda: Router(raises=[invalid]),
    ).build(FastAPI())
    response = app.openapi()["paths"]["/items/{item_id}"]["get"]["responses"]["422"]
    assert response["content"]["application/problem+json"]["schema"] == {
        "oneOf": [
            {"$ref": "#/components/schemas/InvalidInputProblem"},
            {"$ref": "#/components/schemas/RequestValidationProblem"},
        ],
        "discriminator": {
            "propertyName": "code",
            "mapping": {
                "invalid_input": "#/components/schemas/InvalidInputProblem",
                "validation_error": "#/components/schemas/RequestValidationProblem",
            },
        },
    }
