from dataclasses import dataclass

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.dataclasses import dataclass as validated_dataclass

from fastapi_canon import Application, Error, Feature, Router
from fastapi_canon.error import (
    Conflict,
    Forbidden,
    InvalidArgument,
    NotFound,
    RateLimited,
    Unauthenticated,
    Unavailable,
)
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import ErrorConfigurationError


class APIKeyMissingError(Exception):
    pass


class PublicFields(BaseModel):
    retry: int


def fields(error: APIKeyMissingError) -> PublicFields:
    return PublicFields(retry=10)


def test_categories_use_the_same_problem_and_schema_as_error() -> None:
    explicit = Error(
        error=APIKeyMissingError,
        code="api_key_missing",
        status=404,
        extensions=fields,
    )
    concise = NotFound(APIKeyMissingError, extensions=fields)
    documents: list[object] = []
    for mapping in (explicit, concise):
        router = Router()

        @router.get("/keys", raises=[mapping])
        async def keys() -> None:
            raise APIKeyMissingError("secret")

        app = Application(features=[Feature(name="keys", routers=[router])]).build(
            FastAPI()
        )
        documents.append(app.openapi())
        with TestClient(app) as client:
            response = client.get("/keys")
            assert response.status_code == 404
            assert response.json() == {
                "code": "api_key_missing",
                "title": "Api key missing",
                "type": "urn:fastapi-canon:problem/api_key_missing",
                "status": 404,
                "retry": 10,
            }
    assert documents[0] == documents[1]


def test_categories_preserve_explicit_codes_and_catalog_validation() -> None:
    categories = [
        InvalidArgument,
        Unauthenticated,
        Forbidden,
        NotFound,
        Conflict,
        RateLimited,
        Unavailable,
    ]
    assert [category(APIKeyMissingError).status for category in categories] == [
        422,
        401,
        403,
        404,
        409,
        429,
        503,
    ]
    mapping = NotFound(APIKeyMissingError, code="key_missing", title="Unknown key")
    assert (mapping.code, mapping.title) == ("key_missing", "Unknown key")
    with pytest.raises(ErrorConfigurationError, match="code"):
        NotFound(APIKeyMissingError, code="")
    with pytest.raises(ErrorConfigurationError, match="key_missing"):
        ErrorRegistry(errors=[mapping, Conflict(LookupError, code="key_missing")])


class QuotaReached(Exception):
    limit = 7
    secret = "credentials"


class TeamLimit(QuotaReached):
    limit = 9


@dataclass(frozen=True)
class Limit:
    limit: int


class Retry(BaseModel):
    seconds: int = Field(serialization_alias="retryAfter")


def retry_fields(exc: QuotaReached) -> Retry:
    return Retry(seconds=exc.limit)


@pytest.mark.parametrize(
    ("name", "code"),
    [
        pytest.param("BrowserMissingError", "browser_missing", id="error"),
        pytest.param("BrowserMissingException", "browser_missing", id="exception"),
        pytest.param("RetryErrorException", "retry_error", id="one-suffix"),
        pytest.param("ExceptionGroupClosed", "exception_group_closed", id="prefix"),
    ],
)
def test_inferred_codes_drop_one_exception_suffix(name: str, code: str) -> None:
    assert NotFound(type(name, (Exception,), {})).code == code


def test_categories_send_and_document_headers() -> None:
    router = Router()
    limited = RateLimited(QuotaReached, TeamLimit, headers={"Retry-After": "300"})

    @router.get("/limit/{team}", raises=[limited])
    def quota(team: bool) -> None:
        raise TeamLimit if team else QuotaReached

    app = Application(features=[Feature(name="quota", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        for path in ("true", "false"):
            response = client.get("/limit/" + path)
            assert response.status_code == 429
            assert response.headers["Retry-After"] == "300"
    documented = app.openapi()["paths"]["/limit/{team}"]["get"]["responses"]["429"]
    assert "Retry-After" in documented["headers"]


def test_grouped_errors_project_only_declared_fields() -> None:
    mapping = Conflict(QuotaReached, TeamLimit, data=Limit)
    router = Router()

    @router.get("/limit/{team}", raises=[mapping])
    def quota(team: bool) -> None:
        if team:
            raise TeamLimit("private")
        raise QuotaReached("private")

    app = Application(features=[Feature(name="quota", routers=[router])]).build(
        FastAPI()
    )
    schemas = app.openapi()["components"]["schemas"]
    for name in ("TeamLimitProblem", "QuotaReachedProblem"):
        assert "limit" in schemas[name]["required"]
        assert "secret" not in schemas[name]["properties"]
    with TestClient(app) as client:
        for path, code, limit in (
            ("true", "team_limit", 9),
            ("false", "quota_reached", 7),
        ):
            response = client.get("/limit/" + path)
            assert response.status_code == 409
            assert response.json()["code"] == code
            assert response.json()["limit"] == limit
            assert "credentials" not in response.text
            assert "private" not in response.text


def test_typed_converter_preserves_serialization_aliases() -> None:
    router = Router()

    @router.get("/limit", raises=[Conflict(QuotaReached, data=retry_fields)])
    def quota() -> None:
        raise QuotaReached

    app = Application(features=[Feature(name="quota", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        assert client.get("/limit").json()["retryAfter"] == 7
    schema = app.openapi()["components"]["schemas"]["QuotaReachedProblem"]
    assert "retryAfter" in schema["required"]


def test_invalid_projection_declarations() -> None:
    @dataclass
    class Reserved:
        status: int

    with pytest.raises(ErrorConfigurationError, match="reserved"):
        Conflict(QuotaReached, data=Reserved)
    with pytest.raises(ErrorConfigurationError, match="dataclass"):
        Conflict(QuotaReached, data=str)
    with pytest.raises(ErrorConfigurationError, match="extensions"):
        Conflict(QuotaReached, data=Limit, extensions={})
    with pytest.raises(ErrorConfigurationError, match="return annotation"):
        Conflict(QuotaReached, data=lambda error: error)


def test_typed_converter_does_not_repeat_field_validation() -> None:
    class Amount(BaseModel, extra="allow"):
        cents: int

        @field_validator("cents")
        @classmethod
        def convert(cls, value: int) -> int:
            return value * 100

    def amount(exc: QuotaReached) -> Amount:
        return Amount.model_validate({"cents": exc.limit, "private": "secret"})

    router = Router()

    @router.get("/quota", raises=[Conflict(QuotaReached, data=amount)])
    def quota() -> None:
        raise QuotaReached

    app = Application(features=[Feature(name="quota", routers=[router])]).build(
        FastAPI()
    )
    with TestClient(app) as client:
        problem = client.get("/quota").json()
        assert problem["cents"] == 700
        assert "private" not in problem


def test_dataclass_converter_preserves_initialized_fields() -> None:
    @dataclass
    class Amount:
        cents: int

        def __post_init__(self) -> None:
            self.cents *= 100

    @validated_dataclass(config=ConfigDict(strict=True))
    class StrictAmount:
        cents: int

    def amount(exc: QuotaReached) -> Amount:
        return Amount(exc.limit)

    def strict(exc: TeamLimit) -> StrictAmount:
        return StrictAmount(cents=exc.limit)

    router = Router()

    @router.get("/quota", raises=[Conflict(QuotaReached, data=amount)])
    def quota() -> None:
        raise QuotaReached

    @router.get("/team", raises=[Conflict(TeamLimit, data=strict)])
    def team() -> None:
        raise TeamLimit

    app = Application(features=[Feature(name="quota", routers=[router])]).build()
    with TestClient(app) as client:
        assert client.get("/quota").json()["cents"] == 700
        response = client.get("/team")
        assert response.status_code == 409
        assert response.json()["cents"] == 9
