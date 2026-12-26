import re
from math import isfinite
from typing import TypeGuard


def is_single_line(value: object) -> TypeGuard[str]:
    if not isinstance(value, str) or not value.strip():
        return False
    return "\r" not in value and "\n" not in value


def is_operation_name(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and all(
        re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", segment)
        for segment in value.split(".")
    )


def operation_name_error(value: object) -> str:
    return (
        f"{value!r} is not an operation name. Use letters, digits, '_' and '-', and "
        "start each dotted part with a letter or '_'"
    )


def is_positive_number(value: object) -> TypeGuard[float]:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    return isfinite(value) and value > 0
