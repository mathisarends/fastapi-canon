from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from typing import cast

import pytest
from pydantic import BaseModel, ConfigDict, Field

from fastapi_canon.error import Error, ErrorConfigurationError


class SessionNotFound(Exception):
    pass


class SessionFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: int


def make_error(**overrides: object) -> Error[SessionNotFound]:
    values: dict[str, object] = {
        "status": 404,
        "code": "session_not_found",
        "title": "Session not found",
        "type": "https://api.example.com/problems/session_not_found",
    }
    values.update(overrides)
    factory = cast("Callable[..., Error[SessionNotFound]]", Error)
    return factory(error=SessionNotFound, **values)


def test_error_exposes_stable_identity_and_schema_name() -> None:
    error = make_error()

    assert error.error is SessionNotFound
    assert error.exception is SessionNotFound
    assert error.effective_schema_name == "SessionNotFoundProblem"


def test_error_can_be_copied_with_a_new_code() -> None:
    copied = replace(make_error(), code="missing_session")

    assert copied.error is SessionNotFound
    assert copied.code == "missing_session"


def test_error_requires_exception_as_a_keyword() -> None:
    factory = cast("Callable[..., Error[SessionNotFound]]", Error)

    with pytest.raises(TypeError, match="positional"):
        factory(SessionNotFound, status=404, code="session_not_found")
    with pytest.raises(TypeError, match="exception"):
        factory(exception=SessionNotFound, status=404, code="session_not_found")


def test_error_uses_explicit_schema_name() -> None:
    error = make_error(schema_name="MissingSession")

    assert error.effective_schema_name == "MissingSession"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("session_not_found", "Session not found"),
        ("unauthorized", "Unauthorized"),
        ("oauth2_required", "Oauth2 required"),
    ],
)
def test_error_derives_omitted_title_from_code(code: str, expected: str) -> None:
    error = Error(error=SessionNotFound, status=404, code=code)

    assert error.title == expected


def test_error_derives_title_for_explicit_none() -> None:
    error = Error(
        error=SessionNotFound, status=404, code="session_not_found", title=None
    )

    assert error.title == "Session not found"


def test_error_preserves_explicit_title() -> None:
    error = make_error(title="Session ID not found")

    assert error.title == "Session ID not found"


@pytest.mark.parametrize("code", [None, 123, "NOPE", ""])
def test_error_rejects_invalid_code_before_deriving_title(code: object) -> None:
    factory = cast("Callable[..., Error[SessionNotFound]]", Error)

    with pytest.raises(ErrorConfigurationError, match="code must match"):
        factory(error=SessionNotFound, status=404, code=code)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", 399),
        ("status", 600),
        ("status", True),
        ("code", "NOPE"),
        ("title", ""),
        ("title", "   "),
        ("title", "two\nlines"),
        ("title", "two\rlines"),
        ("title", 123),
        ("type", "/relative"),
        ("detail", 123),
        ("description", 123),
        ("schema_name", ""),
        ("example", "not-a-mapping"),
        ("openapi_headers", "not-a-mapping"),
        ("extensions", object()),
        ("headers", object()),
    ],
)
def test_error_rejects_invalid_configuration(field: str, value: object) -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(**{field: value})


def test_error_rejects_non_exception_class() -> None:
    factory = cast("Callable[..., Error[Exception]]", Error)

    with pytest.raises(ErrorConfigurationError):
        factory(error=str, status=400, code="bad_exception", title="Bad exception")


def test_error_requires_extensions_for_model() -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(extensions_model=SessionFields)


def test_error_requires_model_for_callable_extensions() -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(extensions=lambda _exception: {"session_id": 1})


def test_error_infers_extensions_model_from_renderer_annotation() -> None:
    def session_fields(exception: SessionNotFound) -> SessionFields:
        del exception
        return SessionFields(session_id=1)

    error = make_error(extensions=session_fields)

    assert error.extensions_model is SessionFields


def test_error_infers_extensions_model_from_callable_object() -> None:
    class Renderer:
        def __call__(self, exception: SessionNotFound) -> SessionFields:
            del exception
            return SessionFields(session_id=1)

    assert make_error(extensions=Renderer()).extensions_model is SessionFields


def test_error_keeps_an_explicit_extensions_model() -> None:
    class WideFields(SessionFields):
        reason: str | None = None

    def session_fields(exception: SessionNotFound) -> SessionFields:
        del exception
        return SessionFields(session_id=1)

    error = make_error(extensions_model=WideFields, extensions=session_fields)

    assert error.extensions_model is WideFields


def test_error_rejects_inferred_model_with_reserved_members() -> None:
    class InvalidFields(BaseModel):
        value: str = Field(serialization_alias="detail")

    def invalid(exception: SessionNotFound) -> InvalidFields:
        del exception
        return InvalidFields(value="unsafe")

    with pytest.raises(ErrorConfigurationError, match="reserved members"):
        make_error(extensions=invalid)


def test_error_rejects_invalid_extensions_model() -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(extensions_model=str, extensions={"session_id": 1})


@pytest.mark.parametrize(
    "member", ["type", "title", "status", "detail", "instance", "code"]
)
def test_error_rejects_reserved_extension_members(member: str) -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(extensions={member: "collision"})


def test_error_rejects_reserved_model_alias() -> None:
    class InvalidFields(BaseModel):
        value: str = Field(serialization_alias="detail")

    with pytest.raises(ErrorConfigurationError):
        make_error(extensions_model=InvalidFields, extensions={"value": "unsafe"})


def test_error_validates_and_serializes_static_typed_extensions() -> None:
    source = {"session_id": "42"}
    error = make_error(extensions_model=SessionFields, extensions=source)

    source["session_id"] = "changed"
    assert error.extensions == {"session_id": 42}


def test_error_rejects_static_extensions_that_do_not_match_model() -> None:
    with pytest.raises(ErrorConfigurationError) as error:
        make_error(extensions_model=SessionFields, extensions={"session_id": "nope"})

    assert isinstance(error.value.__cause__, Exception)


@pytest.mark.parametrize(
    "extensions",
    [
        pytest.param({1: "invalid key"}, id="non-string-key"),
        pytest.param({"value": object()}, id="arbitrary-object"),
        pytest.param({"value": float("inf")}, id="infinite-number"),
    ],
)
def test_error_rejects_non_json_static_extensions(extensions: object) -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(extensions=extensions)


def test_error_deeply_freezes_static_json() -> None:
    source = {
        "items": [1, {"nested": True}],
        "metadata": {"ready": True},
        "ratio": 0.5,
    }
    error = make_error(extensions=source)

    source["items"] = []
    assert error.extensions == {
        "items": (1, {"nested": True}),
        "metadata": {"ready": True},
        "ratio": 0.5,
    }
    with pytest.raises(TypeError):
        cast("dict[str, object]", error.extensions)["new"] = "value"


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"bad header": "value"}, id="invalid-name"),
        pytest.param({"Content-Type": "text/plain"}, id="content-type"),
        pytest.param({"Retry-After": 10}, id="non-string-value"),
    ],
)
def test_error_rejects_invalid_static_headers(headers: object) -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(headers=headers)


def test_error_freezes_static_headers_and_openapi_headers() -> None:
    headers = {"Retry-After": "10"}
    openapi_headers = {
        "Retry-After": {"schema": {"type": "string"}, "description": "Retry delay"}
    }
    error = make_error(headers=headers, openapi_headers=openapi_headers)

    headers["Retry-After"] = "20"
    openapi_headers["Retry-After"] = {}
    assert error.headers == {"Retry-After": "10"}
    assert error.openapi_headers == {
        "Retry-After": {
            "schema": {"type": "string"},
            "description": "Retry delay",
        }
    }


def test_error_documents_static_headers() -> None:
    error = make_error(headers={"WWW-Authenticate": "Bearer"})

    assert error.openapi_headers == {
        "WWW-Authenticate": {"schema": {"type": "string", "const": "Bearer"}}
    }


def test_openapi_headers_refine_static_headers_case_insensitively() -> None:
    error = make_error(
        headers={"Retry-After": "10", "WWW-Authenticate": "Bearer"},
        openapi_headers={"retry-after": {"schema": {"type": "integer"}}},
    )

    assert error.openapi_headers == {
        "WWW-Authenticate": {"schema": {"type": "string", "const": "Bearer"}},
        "retry-after": {"schema": {"type": "integer"}},
    }


def test_error_without_headers_documents_none() -> None:
    assert make_error().openapi_headers is None
    assert make_error(headers=lambda _exception: {"X-Id": "1"}).openapi_headers is None


def test_error_rejects_non_mapping_openapi_header_definition() -> None:
    with pytest.raises(ErrorConfigurationError):
        make_error(openapi_headers={"Retry-After": "invalid"})


def test_error_freezes_static_example() -> None:
    example = {"type": "urn:example:problem", "status": 404}
    error = make_error(example=example)

    example["status"] = 500
    assert error.example == {"type": "urn:example:problem", "status": 404}


def test_error_accepts_callable_detail_headers_and_typed_extensions() -> None:
    error = make_error(
        detail=lambda _exception: "Missing",
        extensions_model=SessionFields,
        extensions=lambda _exception: SessionFields(session_id=42),
        headers=lambda _exception: {"Retry-After": "10"},
    )

    assert callable(error.detail)
    assert callable(error.extensions)
    assert callable(error.headers)


def test_error_is_frozen() -> None:
    error = make_error()

    with pytest.raises(FrozenInstanceError):
        error.title = "Changed"  # type: ignore[misc]  # Frozen error under test.
