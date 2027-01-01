import datetime as dt
import json
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import pytest
from fastapi import Cookie, FastAPI, Form, Header, Path, Query
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ByteSize,
    EmailStr,
    Field,
    create_model,
)
from pydantic_core import PydanticCustomError

from fastapi_canon.error.issues import validation_issues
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


def _reject(value: str) -> str:
    raise PydanticCustomError("weekday", "Must be a weekday")


def _reject_with_input(value: str) -> str:
    raise PydanticCustomError("weekday", "No weekday: {day}", {"day": value})


def _issue_details(field: Any, value: object) -> dict[str, object]:
    app = FastAPI()
    Values = create_model("Values", value=(field, ...))

    @app.post("/values")
    def save(values: Values) -> None:  # type: ignore[valid-type]  # Each case builds its own model.
        pytest.fail("invalid inputs should not reach the handler")

    ErrorRegistry(errors=[], type_base="https://example.test/problems").install(app)
    with TestClient(app) as client:
        rejected = client.post("/values", json={"value": value})
    assert rejected.status_code == 422
    assert "secret" not in rejected.text
    issue: dict[str, object] = rejected.json()["issues"][0]
    assert len(rejected.json()["issues"]) == 1
    assert issue.pop("path") == ["body", "value"]
    return issue


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (Annotated[str, AfterValidator(_reject)], "secret", "Must be a weekday"),
        (Annotated[str, AfterValidator(_reject_with_input)], "secret", "Invalid value"),
        (AwareDatetime, "2026-01-01T00:00:00", "Input should have timezone info"),
        (ZoneInfo, "secret", "Invalid value"),
        (ByteSize, "1secret", "Invalid value"),
    ],
)
def test_only_fixed_texts_reach_the_client(
    field: Any, value: object, message: str
) -> None:
    assert _issue_details(field, value) == {"code": "invalid_value", "message": message}


def test_raised_texts_stay_private_when_their_context_was_dropped() -> None:
    for kind in ("value_error", "assertion_error"):
        error = {"type": kind, "loc": ("body",), "msg": "Value error, secret"}
        (issue,) = validation_issues([error])
        assert issue.message == "Invalid value"


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        (Annotated[str, Field(min_length=2)], "a", ("too_short", 2, None)),
        (Annotated[str, Field(max_length=2)], "abc", ("too_long", 2, None)),
        (Annotated[list[int], Field(min_length=2)], [1], ("too_short", 2, None)),
        (Annotated[list[int], Field(max_length=1)], [1, 2], ("too_long", 1, None)),
        (Annotated[int, Field(ge=1)], 0, ("too_small", 1, None)),
        (Annotated[int, Field(gt=0)], 0, ("too_small", 0, True)),
        (Annotated[float, Field(le=1.5)], 2, ("too_large", 1.5, None)),
        (Annotated[int, Field(lt=3)], 3, ("too_large", 3, True)),
        (Annotated[Decimal, Field(ge=Decimal("1.50"))], 1, ("too_small", 1.5, None)),
        (
            Annotated[dt.date, Field(gt=dt.date(2026, 1, 1))],
            "2025-01-01",
            ("too_small", None, None),
        ),
        (
            Annotated[float, Field(lt=float("inf"))],
            "inf",
            ("too_large", None, None),
        ),
    ],
)
def test_issues_name_the_numeric_limit_that_was_missed(
    field: Any, value: object, expected: tuple[str, float | None, bool | None]
) -> None:
    issue = _issue_details(field, value)
    assert (issue["code"], issue.get("limit"), issue.get("exclusive")) == expected
    assert None not in issue.values()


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
