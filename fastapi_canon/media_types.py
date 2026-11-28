import re

from fastapi_canon.errors import ErrorConfigurationError

_MEDIA_TYPE_PATTERN = re.compile(
    r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+/[!#$%&'*+.^_`|~0-9A-Za-z-]+$"
)


def normalize_media_type(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or _MEDIA_TYPE_PATTERN.fullmatch(value) is None:
        msg = "media_type must be a valid type/subtype string or None"
        raise ErrorConfigurationError(msg)
    return value.lower()
