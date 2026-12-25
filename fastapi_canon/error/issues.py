from collections.abc import Iterable, Mapping
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict


class ValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: list[str | int]
    message: str
    code: str


class _IssueDescription(NamedTuple):
    code: str
    message: str


_INVALID = _IssueDescription("invalid_value", "Invalid value")


def _safe_messages() -> dict[str, _IssueDescription]:
    issues: dict[str, _IssueDescription] = {}
    for code, message, kinds in (
        (
            "required",
            "Field required",
            (
                "missing",
                "missing_argument",
                "missing_keyword_only_argument",
                "missing_positional_only_argument",
            ),
        ),
        (
            "unexpected_field",
            "Unexpected field",
            ("extra_forbidden", "unexpected_keyword_argument"),
        ),
        (
            "invalid_integer",
            "Expected an integer",
            ("int_type", "int_parsing", "int_parsing_size", "int_from_float"),
        ),
        (
            "invalid_number",
            "Expected a number",
            (
                "float_type",
                "float_parsing",
                "finite_number",
                "decimal_parsing",
                "decimal_type",
            ),
        ),
        ("invalid_boolean", "Expected a boolean", ("bool_type", "bool_parsing")),
        (
            "invalid_string",
            "Expected a string",
            ("string_type", "string_sub_type", "string_unicode"),
        ),
        ("invalid_array", "Expected an array", ("list_type", "tuple_type", "set_type")),
        (
            "invalid_object",
            "Expected an object",
            ("model_type", "model_attributes_type", "dict_type", "mapping_type"),
        ),
        ("invalid_json", "Invalid JSON", ("json_invalid", "json_type")),
        (
            "invalid_choice",
            "Invalid choice",
            ("literal_error", "enum", "union_tag_invalid", "union_tag_not_found"),
        ),
        ("too_small", "Value too small", ("greater_than", "greater_than_equal")),
        ("too_large", "Value too large", ("less_than", "less_than_equal")),
        (
            "too_short",
            "Value too short",
            ("string_too_short", "bytes_too_short", "too_short"),
        ),
        (
            "too_long",
            "Value too long",
            ("string_too_long", "bytes_too_long", "too_long"),
        ),
        ("invalid_email", "Invalid email address", ("invalid_email", "email_parsing")),
        (
            "invalid_format",
            "Invalid format",
            (
                "string_pattern_mismatch",
                "url_parsing",
                "uuid_parsing",
                "date_parsing",
                "datetime_parsing",
            ),
        ),
    ):
        issues.update(dict.fromkeys(kinds, _IssueDescription(code, message)))
    return issues


_ISSUES = _safe_messages()


def validation_issues(
    errors: Iterable[Mapping[str, object]], *, source: str | None = None
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for error in errors:
        kind = error.get("type")
        code, message = (
            _ISSUES.get(kind, _INVALID) if isinstance(kind, str) else _INVALID
        )
        path: list[str | int] = [source] if source is not None else []
        location = error.get("loc")
        if isinstance(location, tuple | list):
            path.extend(part for part in location if type(part) in (str, int))
        issues.append(ValidationIssue(path=path, code=code, message=message))
    return issues
