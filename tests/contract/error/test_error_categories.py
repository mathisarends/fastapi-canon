import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from fastapi_canon import Composition, Error, Feature, Router, public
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
        router = Router(requires=public)

        @router.get("/keys", raises=[mapping])
        async def keys() -> None:
            raise APIKeyMissingError("secret")

        app = Composition(features=[Feature(name="keys", routers=[router])]).build(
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
