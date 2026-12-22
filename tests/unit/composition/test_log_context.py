import asyncio

import pytest
from structlog.contextvars import bind_contextvars, bound_contextvars, get_contextvars

from fastapi_canon.composition.log_context import log_context


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
def test_context_starts_empty_and_restores_the_caller(
    failure: type[BaseException],
) -> None:
    with bound_contextvars(tenant="acme", request_id="outer"):
        with pytest.raises(failure), log_context(request_id="inner"):
            assert get_contextvars() == {"request_id": "inner"}
            bind_contextvars(tenant="other", step=2)
            raise failure
        assert get_contextvars() == {"tenant": "acme", "request_id": "outer"}
