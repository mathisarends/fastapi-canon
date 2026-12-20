from typing import Any

import pytest

from fastapi_canon import Composition
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.logging import Logging, RequestLogging


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"service": " "}, id="blank-service"),
        pytest.param({"level": "VERBOSE"}, id="unknown-level"),
        pytest.param({"format": "color"}, id="unknown-format"),
        pytest.param({"dependencies": "ERRORS"}, id="unknown-dependency-level"),
        pytest.param({"overrides": {"httpx": "TRACE"}}, id="unknown-override-level"),
        pytest.param({"overrides": {"": "DEBUG"}}, id="empty-override-name"),
        pytest.param({"requests": True}, id="boolean-requests"),
    ],
)
def test_invalid_logging_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        Logging(**{"service": "demo", **options})


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"slow_ms": -1}, id="negative-slow-ms"),
        pytest.param({"slow_ms": float("nan")}, id="nan-slow-ms"),
        pytest.param({"exclude_success": "/health"}, id="string-exclusion"),
        pytest.param({"exclude_success": ["health"]}, id="relative-exclusion"),
    ],
)
def test_invalid_request_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        RequestLogging(**options)


def test_composition_snapshots_mutable_inputs() -> None:
    routes = ["/health"]
    levels: dict[str, Any] = {"httpx": "INFO"}
    composition = Composition(
        logging=Logging(
            service="test",
            overrides=levels,
            requests=RequestLogging(exclude_success=routes),
        )
    )
    routes.clear()
    levels.clear()
    assert composition.logging is not None
    assert composition.logging.overrides == {"httpx": "INFO"}
    assert composition.logging.requests.exclude_success == ("/health",)
