from typing import Any

import pytest
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets import (
    Middleware,
    WebSocketOptions,
)
from fastapi_canon.websockets.options import apply_websocket_options


async def context() -> object:
    return object()


def test_extend_adds_sequences_after_the_base_and_keeps_the_base() -> None:
    first, second = Middleware(), Middleware()
    base = WebSocketOptions(context=context, middleware=[first])

    extended = base.extend(middleware=[second], strict_errors=False)

    assert extended.middleware == (first, second)
    assert extended.context is context
    assert extended.strict_errors is False
    assert base.middleware == (first,)
    assert base.strict_errors is None


def test_declarations_append_to_shared_sequences_and_fill_unset_scalars() -> None:
    first, second = Middleware(), Middleware()
    defaults = WebSocketOptions(context=context, middleware=[first])

    options = apply_websocket_options(defaults, {"middleware": [second], "version": 2})

    assert options == {
        "context": context,
        "middleware": (first, second),
        "version": 2,
    }


@pytest.mark.parametrize(
    "options",
    [{"context": None}, {"strict_errors": False}],
    ids=["explicit-none", "explicit-false"],
)
def test_declarations_cannot_replace_a_shared_scalar(options: dict[str, Any]) -> None:
    defaults = WebSocketOptions(context=context, strict_errors=True)

    with pytest.raises(ConfigurationError, match="already set"):
        apply_websocket_options(defaults, options)


def test_extend_cannot_replace_a_shared_scalar() -> None:
    defaults = WebSocketOptions(strict_errors=True)

    with pytest.raises(ConfigurationError, match="strict_errors"):
        defaults.extend(strict_errors=False)


def test_shared_sequences_reject_strings() -> None:
    with pytest.raises(ConfigurationError, match="hooks"):
        WebSocketOptions(hooks="invalid")  # type: ignore[arg-type]  # Invalid hook under test.
