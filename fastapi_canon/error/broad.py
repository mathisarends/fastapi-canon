from fastapi_canon.diagnostics import CheckIssue

from .contracts import AnyError

_BROAD_EXCEPTIONS = frozenset(
    {
        Exception,
        ValueError,
        TypeError,
        KeyError,
        LookupError,
        RuntimeError,
        AttributeError,
        OSError,
    }
)


def broad_error_issue(
    error: AnyError, *, feature_names: tuple[str, ...]
) -> CheckIssue | None:
    if error.exception not in _BROAD_EXCEPTIONS:
        return None
    name = error.exception.__name__
    exposure = (
        " Its detail callable exposes their messages." if callable(error.detail) else ""
    )
    return CheckIssue(
        "canon.errors.W001",
        f"Error {error.code!r} maps {name}, which internal bugs also raise." + exposure,
        f"Map an exception class your application owns instead of {name}.",
        severity="warning",
        feature_names=feature_names,
    )
