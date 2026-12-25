from fastapi_canon.codegen import snake_case


def slug(value: str) -> str:
    return snake_case(value).replace("_", "-") or "streams"
