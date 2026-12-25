from math import isfinite
from typing import TypeGuard


def is_single_line(value: object) -> TypeGuard[str]:
    if not isinstance(value, str) or not value.strip():
        return False
    return "\r" not in value and "\n" not in value


def is_positive_number(value: object) -> TypeGuard[float]:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    return isfinite(value) and value > 0
