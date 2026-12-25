from collections.abc import Sequence

from fastapi_canon.codegen import snake_case


def client_path(operation_id: str, tags: Sequence[str]) -> tuple[tuple[str, ...], str]:
    *namespace, member = operation_id.split(".")
    if namespace:
        return tuple(namespace), member
    return (tags[0] if tags else "streams",), operation_id


def slug(value: str) -> str:
    return snake_case(value).replace("_", "-") or "streams"
