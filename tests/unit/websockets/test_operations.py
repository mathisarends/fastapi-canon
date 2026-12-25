from collections.abc import AsyncIterator

import pytest
from fastapi_canon import Router, gate
from fastapi_canon.errors import ConfigurationError


@gate
def admit() -> bool:
    return True


async def find() -> str:
    return "found"


async def watch() -> AsyncIterator[str]:
    yield "found"


@pytest.mark.parametrize(
    ("operation", "handler", "options", "called"),
    [
        ("method", find, {"requires": admit}, "method(requires=...)(find)"),
        ("method", find, {"idempotent": True}, "method(idempotent=...)(find)"),
        ("stream", watch, {"requires": [admit]}, "stream(requires=...)(watch)"),
    ],
)
def test_options_beside_a_function_are_rejected(
    operation: str, handler: object, options: dict[str, object], called: str
) -> None:
    router = Router(namespace="jobs")

    with pytest.raises(ConfigurationError) as raised:
        getattr(router.ws, operation)(handler, **options)

    assert f"router.ws.{called}" in str(raised.value)
    assert not router.declares_operations
