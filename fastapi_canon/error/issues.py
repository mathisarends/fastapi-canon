import math
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any, Literal, NamedTuple

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)
from pydantic.json_schema import SkipJsonSchema
from starlette.datastructures import FormData

type IssueCode = Literal[
    "required",
    "unexpected_field",
    "invalid_integer",
    "invalid_number",
    "invalid_boolean",
    "invalid_string",
    "invalid_array",
    "invalid_object",
    "invalid_json",
    "invalid_choice",
    "invalid_email",
    "invalid_format",
    "invalid_value",
    "too_small",
    "too_large",
    "too_short",
    "too_long",
]


def _without_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class ValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: list[str | int]
    message: str
    code: str
    limit: int | float | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=_without_default
    )
    exclusive: bool | SkipJsonSchema[None] = Field(
        default=None, json_schema_extra=_without_default
    )

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]  # A return annotation would replace the JSON Schema.
        return {
            name: value for name, value in handler(self).items() if value is not None
        }


class _IssueDescription(NamedTuple):
    code: IssueCode
    message: str


class _Limit(NamedTuple):
    key: str
    exclusive: bool | None = None


_LIMITS = {
    "greater_than": _Limit("gt", exclusive=True),
    "greater_than_equal": _Limit("ge"),
    "less_than": _Limit("lt", exclusive=True),
    "less_than_equal": _Limit("le"),
    "string_too_short": _Limit("min_length"),
    "bytes_too_short": _Limit("min_length"),
    "too_short": _Limit("min_length"),
    "string_too_long": _Limit("max_length"),
    "bytes_too_long": _Limit("max_length"),
    "too_long": _Limit("max_length"),
}
_RAISED_KINDS = frozenset({"value_error", "assertion_error"})
_INVALID = _IssueDescription("invalid_value", "Invalid value")
_EMAIL = _IssueDescription("invalid_email", "Invalid email address")
_SCHEMA_LABELS = frozenset(
    {
        "dict",
        "list",
        "tuple",
        "set",
        "frozenset",
        "literal",
        "enum",
        "union",
        "tagged-union",
        "chain",
        "lax-or-strict",
        "json-or-python",
        "is-instance",
        "is-subclass",
        "nullable",
        "constrained-str",
        "function-after",
        "function-before",
        "function-plain",
        "function-wrap",
    }
)


def _safe_messages() -> dict[str, _IssueDescription]:
    issues: dict[str, _IssueDescription] = {}
    groups = (
        (
            _IssueDescription("required", "Field required"),
            (
                "missing",
                "missing_argument",
                "missing_keyword_only_argument",
                "missing_positional_only_argument",
            ),
        ),
        (
            _IssueDescription("unexpected_field", "Unexpected field"),
            ("extra_forbidden", "unexpected_keyword_argument"),
        ),
        (
            _IssueDescription("invalid_integer", "Expected an integer"),
            ("int_type", "int_parsing", "int_parsing_size", "int_from_float"),
        ),
        (
            _IssueDescription("invalid_number", "Expected a number"),
            (
                "float_type",
                "float_parsing",
                "finite_number",
                "decimal_parsing",
                "decimal_type",
            ),
        ),
        (
            _IssueDescription("invalid_boolean", "Expected a boolean"),
            ("bool_type", "bool_parsing"),
        ),
        (
            _IssueDescription("invalid_string", "Expected a string"),
            ("string_type", "string_not_ascii", "string_unicode"),
        ),
        (
            _IssueDescription("invalid_array", "Expected an array"),
            ("list_type", "tuple_type", "set_type"),
        ),
        (
            _IssueDescription("invalid_object", "Expected an object"),
            ("model_type", "model_attributes_type", "dict_type", "mapping_type"),
        ),
        (
            _IssueDescription("invalid_json", "Invalid JSON"),
            ("json_invalid", "json_type"),
        ),
        (
            _IssueDescription("invalid_choice", "Invalid choice"),
            ("literal_error", "enum", "union_tag_invalid", "union_tag_not_found"),
        ),
        (
            _IssueDescription("too_small", "Value too small"),
            ("greater_than", "greater_than_equal"),
        ),
        (
            _IssueDescription("too_large", "Value too large"),
            ("less_than", "less_than_equal"),
        ),
        (
            _IssueDescription("too_short", "Value too short"),
            ("string_too_short", "bytes_too_short", "too_short"),
        ),
        (
            _IssueDescription("too_long", "Value too long"),
            ("string_too_long", "bytes_too_long", "too_long"),
        ),
        (
            _IssueDescription("invalid_format", "Invalid format"),
            (
                "string_pattern_mismatch",
                "url_parsing",
                "uuid_parsing",
                "url_scheme",
                "url_syntax_violation",
                "uuid_version",
                "date_parsing",
                "date_from_datetime_parsing",
                "date_from_datetime_inexact",
                "datetime_parsing",
                "datetime_from_date_parsing",
                "datetime_object_invalid",
                "time_parsing",
                "time_delta_parsing",
            ),
        ),
    )
    for description, kinds in groups:
        issues.update(dict.fromkeys(kinds, description))
    return issues


_ISSUES = _safe_messages()


def validation_issues(
    errors: Iterable[Mapping[str, object]],
    *,
    source: str | None = None,
    inputs: object = None,
) -> list[ValidationIssue]:
    entries = [(error, _location(error)) for error in errors]
    union_prefixes: set[tuple[str | int, ...]] = set()
    for _, location in entries:
        for position, part in enumerate(location):
            if isinstance(part, str) and _is_schema_label(part):
                union_prefixes.add(location[:position])
    issues: list[ValidationIssue] = []
    for error, location in entries:
        code, message = _description(error)
        path: list[str | int] = [source] if source is not None else []
        if source is not None and inputs is not None:
            path.extend(
                _input_location(location, inputs, error, missing=code == "required")
            )
        elif (
            source is None
            and location[:1] == ("body",)
            and error.get("type") != "json_invalid"
        ):
            body_location = (
                location[1:]
                if inputs is None
                else _input_location(
                    location[1:], inputs, error, missing=code == "required"
                )
            )
            path.append("body")
            path.extend(body_location)
        elif (
            source is None
            and location
            and location[0] in {"query", "path", "header", "cookie"}
        ):
            path.extend(location[:2])
            path.extend(part for part in location[2:] if isinstance(part, int))
        else:
            for position, part in enumerate(location):
                if location[:position] not in union_prefixes:
                    path.append(part)
        limit, exclusive = _missed_limit(error)
        issues.append(
            ValidationIssue(
                path=path, code=code, message=message, limit=limit, exclusive=exclusive
            )
        )
    return issues


def _input_location(
    location: tuple[str | int, ...],
    value: object,
    error: Mapping[str, object],
    *,
    missing: bool,
) -> list[str | int]:
    path: list[str | int] = []
    rejected = error.get("input", object())
    sibling: list[str | int] | None = None
    for index, key in enumerate(location):
        if missing and value is rejected:
            return [*path, location[-1]]
        if isinstance(value, Mapping) and key in value:
            if location[-1] in value and value[location[-1]] is rejected:
                sibling = [*path, location[-1]]
            value = value.getlist(key) if isinstance(value, FormData) else value[key]
        elif isinstance(value, list) and isinstance(key, int) and 0 <= key < len(value):
            value = value[key]
        elif not (missing and index == len(location) - 1):
            continue
        path.append(key)
    if sibling is not None and (value is not rejected or path[-1] != location[-1]):
        return sibling
    return path


def _location(error: Mapping[str, object]) -> tuple[str | int, ...]:
    raw = error.get("loc")
    if not isinstance(raw, tuple | list):
        return ()
    return tuple(part for part in raw if type(part) in (str, int))


def _is_schema_label(part: str) -> bool:
    label, separator, _ = part.partition("[")
    if not separator or not part.endswith("]"):
        return False
    return label in _SCHEMA_LABELS or "function-" in part


def _description(error: Mapping[str, object]) -> _IssueDescription:
    kind = error.get("type")
    message = error.get("msg")
    if (
        kind == "value_error"
        and isinstance(message, str)
        and message.startswith("value is not a valid email address:")
    ):
        return _EMAIL
    if not isinstance(kind, str):
        return _INVALID
    if kind in _ISSUES:
        return _ISSUES[kind]
    may_repeat_input = kind in _RAISED_KINDS or bool(error.get("ctx"))
    if may_repeat_input or not isinstance(message, str):
        return _INVALID
    return _INVALID._replace(message=message)


def _missed_limit(
    error: Mapping[str, object],
) -> tuple[int | float | None, bool | None]:
    kind, context = error.get("type"), error.get("ctx")
    if not isinstance(kind, str) or not isinstance(context, Mapping):
        return None, None
    limit = _LIMITS.get(kind)
    value = None if limit is None else _number(context.get(limit.key))
    if limit is None or value is None:
        return None, None
    return value, limit.exclusive


def _number(value: object) -> int | float | None:
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value if isinstance(value, int) else None
