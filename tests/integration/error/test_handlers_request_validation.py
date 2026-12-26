import datetime as dt
import json
from typing import Annotated, Any, Literal

import pytest
from fastapi import Cookie, FastAPI, Form, Header, Path, Query
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import AfterValidator, BaseModel, EmailStr, Field

from fastapi_canon.error.registry import ErrorRegistry


class Body(BaseModel):
    count: int


def make_app() -> FastAPI:
    app = FastAPI()

    @app.post("/body")
    async def body(payload: Body) -> None:
        del payload

    @app.get("/path/{item_id}")
    async def path(item_id: Annotated[int, Path()]) -> None:
        del item_id

    @app.get("/query")
    async def query(limit: Annotated[int, Query()]) -> None:
        del limit

    @app.get("/repeated")
    async def repeated(ids: Annotated[list[int], Query()]) -> None:
        del ids

    @app.post("/form")
    async def form(tags: Annotated[list[int], Form()]) -> None:
        del tags

    @app.get("/header")
    async def header(request_id: Annotated[str, Header(alias="X-Request-ID")]) -> None:
        del request_id

    @app.get("/cookie")
    async def cookie(session: Annotated[str, Cookie()]) -> None:
        del session

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    return app


@pytest.mark.parametrize(
    ("method", "path", "kwargs", "expected"),
    [
        (
            "post",
            "/body",
            {"json": {"count": "private input"}},
            {
                "path": ["body", "count"],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/path/not-an-int",
            {},
            {
                "path": ["path", "item_id"],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/query",
            {},
            {
                "path": ["query", "limit"],
                "code": "required",
                "message": "Field required",
            },
        ),
        (
            "get",
            "/repeated?ids=1&ids=private input",
            {},
            {
                "path": ["query", "ids", 1],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "post",
            "/form",
            {"data": {"tags": ["1", "private input"]}},
            {
                "path": ["body", "tags", 1],
                "code": "invalid_integer",
                "message": "Expected an integer",
            },
        ),
        (
            "get",
            "/header",
            {},
            {
                "path": ["header", "X-Request-ID"],
                "code": "required",
                "message": "Field required",
            },
        ),
        (
            "get",
            "/cookie",
            {},
            {
                "path": ["cookie", "session"],
                "code": "required",
                "message": "Field required",
            },
        ),
    ],
)
def test_validation_location_is_stable_and_private_input_is_omitted(
    method: str,
    path: str,
    kwargs: dict[str, Any],
    expected: dict[str, object],
) -> None:
    with TestClient(make_app()) as client:
        response = client.request(method, path, **kwargs)
    problem = response.json()

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert problem["code"] == "validation_error"
    assert problem["issues"] == [expected]
    assert "private input" not in response.text


def check_internal_ledger(value: str) -> str:
    raise ValueError(f"rejected: {value}")


def test_validation_paths_hide_internal_union_labels_and_keep_wire_locations() -> None:
    class PrivateOwner(BaseModel):
        name: int

    class PrivateTeam(BaseModel):
        code: int

    class Item(BaseModel):
        owner: PrivateOwner | PrivateTeam
        account: Annotated[str, AfterValidator(check_internal_ledger)] | int
        history: (
            list[Annotated[str, AfterValidator(check_internal_ledger)]] | dict[str, int]
        )
        external_id: int = Field(alias="list[id]")

    app = FastAPI()

    @app.post("/items")
    def save(items: list[Item]) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.post(
            "/items",
            json=[
                {
                    "account": "secret",
                    "history": ["secret"],
                    "list[id]": "secret",
                    "owner": {"name": "secret"},
                }
            ],
        )
    assert rejected.status_code == 422
    assert "secret" not in rejected.text
    assert "check_internal_ledger" not in rejected.text
    assert {tuple(i["path"]) for i in rejected.json()["issues"]} == {
        ("body", 0, "account"),
        ("body", 0, "history", 0),
        ("body", 0, "history"),
        ("body", 0, "list[id]"),
        ("body", 0, "owner", "name"),
        ("body", 0, "owner", "code"),
    }


def test_union_tag_matching_a_sibling_key_does_not_redirect_issues() -> None:
    class Bank(BaseModel):
        kind: Literal["bank"]
        bank: str
        account_id: int

    class Card(BaseModel):
        kind: Literal["card"]
        card_id: int

    class Payment(BaseModel):
        method: Bank | Card = Field(discriminator="kind")

    app = FastAPI()

    @app.post("/payments")
    def pay(payment: Payment) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        for fields in ({"account_id": "bad"}, {"account_id": "ABC"}, {}):
            method = {"kind": "bank", "bank": "ABC", **fields}
            response = client.post("/payments", json={"method": method})
            assert response.status_code == 422
            assert "ABC" not in response.text
            assert response.json()["issues"][0]["path"] == [
                "body",
                "method",
                "account_id",
            ]


def test_dates_times_and_email_have_specific_safe_issue_codes() -> None:
    pytest.importorskip("email_validator")

    class Event(BaseModel):
        date: dt.date
        stamp: dt.datetime
        at: dt.time
        recipient: EmailStr

    app = FastAPI()

    @app.post("/events")
    def save_event(event: Event) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.post(
            "/events", json=dict.fromkeys(Event.model_fields, "private-input")
        )
    assert rejected.status_code == 422
    assert "private-input" not in rejected.text
    assert {
        issue["path"][-1]: issue["code"] for issue in rejected.json()["issues"]
    } == {
        "date": "invalid_format",
        "stamp": "invalid_format",
        "at": "invalid_format",
        "recipient": "invalid_email",
    }


def test_query_union_paths_keep_repeated_wire_aliases_and_hide_type_names() -> None:
    app = FastAPI()

    @app.get("/items")
    def items(keys: Annotated[list[int | bool], Query(alias="list[id]")]) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.get("/items", params={"list[id]": ["1", "bad"]})
    assert rejected.status_code == 422
    assert {tuple(i["path"]) for i in rejected.json()["issues"]} == {
        ("query", "list[id]", 1)
    }


def test_errors_raised_by_the_application_keep_their_declared_location() -> None:
    location = ["body", "items", 3, "list[id]"]
    app = FastAPI()

    @app.post("/orders")
    def create(body: dict[str, Any]) -> None:
        raise RequestValidationError(
            [{"type": "value_error", "loc": location, "msg": "secret", "input": None}]
        )

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.post("/orders", json={"items": []})
    assert rejected.status_code == 422
    assert "secret" not in rejected.text
    assert [issue["path"] for issue in rejected.json()["issues"]] == [location]


@pytest.mark.parametrize("submitted", ["private-input", None])
def test_scalar_body_rejected_by_a_union_has_no_model_in_the_path(
    submitted: str | None,
) -> None:
    class PrivateOwner(BaseModel):
        name: str

    class PrivateTeam(BaseModel):
        code: int

    app = FastAPI()

    @app.post("/items")
    def save(owner: PrivateOwner | PrivateTeam) -> None:
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.post(
            "/items",
            content=json.dumps(submitted),
            headers={"content-type": "application/json"},
        )
    assert rejected.status_code == 422
    assert {tuple(i["path"]) for i in rejected.json()["issues"]} == {("body",)}
