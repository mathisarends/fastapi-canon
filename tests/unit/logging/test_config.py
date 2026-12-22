from typing import Any

import pytest

from fastapi_canon import Composition
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.logging import Logging, Redaction, RequestLogging


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"stream": "file"}, id="unknown-stream"),
        pytest.param({"fields": {"service": "other"}}, id="shadowed-identity"),
        pytest.param({"fields": {"invalid": []}}, id="nested-field"),
        pytest.param({"fields": {"invalid": float("inf")}}, id="infinite-field"),
        pytest.param({"include_extra": "attempt"}, id="string-extra"),
        pytest.param({"include_extra": ["_record"]}, id="internal-extra"),
        pytest.param({"include_extra": ["trace_id"]}, id="shadowed-trace"),
        pytest.param({"redaction": False}, id="redaction-disabled"),
        pytest.param({"level": "VERBOSE"}, id="unknown-level"),
        pytest.param({"format": "color"}, id="unknown-format"),
        pytest.param({"dependencies": "ERRORS"}, id="unknown-dependency-level"),
        pytest.param({"overrides": {"httpx": "TRACE"}}, id="unknown-override-level"),
        pytest.param({"overrides": {"": "DEBUG"}}, id="empty-override-name"),
        pytest.param({"requests": True}, id="boolean-requests"),
        pytest.param({"level": "OFF"}, id="disabled-level"),
        pytest.param({"exclusive": "root"}, id="string-exclusive"),
    ],
)
def test_invalid_logging_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        Logging(**options)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"keys": "password"}, id="string-keys"),
        pytest.param({"query_params": [""]}, id="empty-query-name"),
        pytest.param({"patterns": ["not compiled"]}, id="string-pattern"),
    ],
)
def test_invalid_redaction_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        Redaction(**options)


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
    fields = {"schema_version": 1}
    extra = ["attempt"]
    keys = ["pin"]
    levels: dict[str, Any] = {"httpx": "INFO"}
    composition = Composition(
        service="test",
        logging=Logging(
            overrides=levels,
            fields=fields,
            include_extra=extra,
            redaction=Redaction(keys=keys),
            requests=RequestLogging(exclude_success=routes),
        ),
    )
    routes.clear()
    fields.clear()
    extra.clear()
    keys.clear()
    levels.clear()
    assert composition.logging is not None
    assert composition.logging.overrides == {"httpx": "INFO"}
    assert composition.logging.fields == {"schema_version": 1}
    assert composition.logging.include_extra == ("attempt",)
    assert composition.logging.redaction.keys == ("pin",)
    assert composition.logging.requests.exclude_success == ("/health",)
