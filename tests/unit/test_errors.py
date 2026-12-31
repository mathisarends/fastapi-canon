from collections.abc import Callable

import pytest

from fastapi_canon import (
    Application,
    BinaryBody,
    CanonResponse,
    Error,
    Router,
    WebSocket,
)
from fastapi_canon.errors import (
    CanonError,
    ConfigurationError,
    ErrorConfigurationError,
    FeatureConfigurationError,
    MissingDependencyError,
    ResponseConfigurationError,
)
from fastapi_canon.integrations.base import IntegrationError
from fastapi_canon.websockets.errors import ProtocolDefinitionError


@pytest.mark.parametrize(
    ("declaration", "kwargs", "expected", "message"),
    [
        (Router, {"websocket": "/ws"}, ConfigurationError, "websocket.*WebSocket"),
        (
            Application,
            {"websocket": "/ws"},
            FeatureConfigurationError,
            "websocket.*WebSocket",
        ),
        (WebSocket, {"timeout": 3}, ProtocolDefinitionError, "timeout.*expected"),
        (BinaryBody, {"media_type": None}, ConfigurationError, "media_type.*string"),
        (BinaryBody, {"media_type": "bad"}, ConfigurationError, "media_type.*string"),
        (
            CanonResponse,
            {"media_type": "bad"},
            ResponseConfigurationError,
            "media_type.*string",
        ),
        (
            Error,
            {"error": KeyError, "status": 200, "code": "invalid"},
            ErrorConfigurationError,
            "status",
        ),
    ],
)
def test_declaration_errors_share_a_base(
    declaration: Callable[..., object],
    kwargs: dict[str, object],
    expected: type[ConfigurationError],
    message: str,
) -> None:
    with pytest.raises(ConfigurationError, match=message) as caught:
        declaration(**kwargs)
    assert type(caught.value) is expected


def test_specialized_failures_have_distinct_catch_points() -> None:
    assert issubclass(IntegrationError, ConfigurationError)
    assert issubclass(MissingDependencyError, CanonError)
    assert not issubclass(MissingDependencyError, ConfigurationError)
    for failure in (
        FeatureConfigurationError,
        ResponseConfigurationError,
        IntegrationError,
        ProtocolDefinitionError,
    ):
        assert not issubclass(failure, ErrorConfigurationError)
