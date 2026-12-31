from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BeforeValidator, TypeAdapter
from pydantic.fields import FieldInfo


def _timestamp(value: object) -> object:
    if isinstance(value, datetime):
        offset = value.utcoffset()
        if offset is not None and offset.total_seconds() % 60:
            raise ValueError("RFC 3339 requires a whole-minute UTC offset")
    elif not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        raise ValueError("Expected an RFC 3339 timestamp with a UTC offset")
    return value


DateTime = Annotated[datetime, AwareDatetime, BeforeValidator(_timestamp)]


def constrained(field: FieldInfo) -> BeforeValidator:
    adapter = TypeAdapter(Annotated[str, field])

    def validate(value: object) -> object:
        if isinstance(value, datetime):
            adapter.validate_python(value.isoformat().replace("+00:00", "Z"))
        elif isinstance(value, UUID):
            adapter.validate_python(str(value))
        else:
            return adapter.validate_python(value)
        return value

    return BeforeValidator(validate)
