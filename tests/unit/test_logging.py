from typing import Any

import pytest

from fastapi_canon import Composition
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.logging import Logging, RequestLogging


@pytest.mark.parametrize(
    "options",
    [
        {"service": " "},
        {"level": "VERBOSE"},
        {"format": "color"},
        {"dependencies": "ERRORS"},
        {"overrides": {"httpx": "TRACE"}},
        {"overrides": {"": "DEBUG"}},
        {"requests": True},
    ],
)
def test_invalid_logging_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        Logging(**{"service": "demo", **options})


@pytest.mark.parametrize(
    "options",
    [
        {"slow_ms": -1},
        {"slow_ms": float("nan")},
        {"exclude_success": "/health"},
        {"exclude_success": ["health"]},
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
