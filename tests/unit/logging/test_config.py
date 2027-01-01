from typing import Any, cast, get_type_hints

import pytest
from pydantic import SecretBytes, SecretStr

from fastapi_canon import Application, ref
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.logging import (
    JobLogging,
    Logging,
    Redaction,
    RequestLogging,
    register_secrets,
)


class _Deployment:
    level = "DEBUG"
    dependencies = "ERROR"
    format = "console"
    stream = "stdout"


def test_logging_constructor_annotations_resolve() -> None:
    hints = get_type_hints(Logging.__init__)
    assert hints["redaction"] is Redaction
    assert hints["requests"] is RequestLogging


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
        pytest.param({"include_extra": ["outcome"]}, id="shadowed-outcome"),
        pytest.param({"include_extra": ["operation"]}, id="shadowed-operation"),
        pytest.param({"fields": {"job_name": "task"}}, id="shadowed-job-name"),
        pytest.param({"fields": {"job_id": "id"}}, id="shadowed-job-id"),
        pytest.param({"redaction": False}, id="redaction-disabled"),
        pytest.param({"level": "VERBOSE"}, id="unknown-level"),
        pytest.param({"format": "color"}, id="unknown-format"),
        pytest.param({"dependencies": "ERRORS"}, id="unknown-dependency-level"),
        pytest.param({"overrides": {"httpx": "TRACE"}}, id="unknown-override-level"),
        pytest.param({"overrides": {"": "DEBUG"}}, id="empty-override-name"),
        pytest.param({"requests": True}, id="boolean-requests"),
        pytest.param({"level": "OFF"}, id="disabled-level"),
        pytest.param({"exclusive": "root"}, id="string-exclusive"),
        pytest.param(
            {"overrides": {"httpx": ref(_Deployment).level}}, id="referenced-override"
        ),
        pytest.param({"exclusive": ref(_Deployment).stream}, id="referenced-flag"),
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
        pytest.param({"secrets": SecretStr("long-enough")}, id="single-secret"),
        pytest.param({"secret_source": 42}, id="invalid-secret-source"),
    ],
)
def test_invalid_redaction_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        Redaction(**options)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"slow_ms": -1}, id="negative-slow-ms"),
        pytest.param({"enabled": "false"}, id="string-enabled"),
        pytest.param({"slow_ms": float("nan")}, id="nan-slow-ms"),
        pytest.param({"exclude_success": "/health"}, id="string-exclusion"),
        pytest.param({"exclude_success": ["health"]}, id="relative-exclusion"),
    ],
)
def test_invalid_request_settings(options: dict[str, Any]) -> None:
    with pytest.raises(FeatureConfigurationError):
        RequestLogging(**options)


@pytest.mark.parametrize(
    "name", ["completed", "client_error", "server_error", "slow", "aborted"]
)
def test_request_levels_reject_logger_switches(name: str) -> None:
    options: dict[str, Any] = {name: "OFF"}
    with pytest.raises(FeatureConfigurationError, match=name):
        RequestLogging(**options)


@pytest.mark.parametrize("name", ["completed", "failed", "cancelled", "slow"])
def test_job_levels_reject_unknown_names(name: str) -> None:
    options: dict[str, Any] = {name: "TRACE"}
    with pytest.raises(FeatureConfigurationError, match=name):
        JobLogging(**options)


@pytest.mark.parametrize(
    "secret",
    [
        pytest.param("plain-text-value", id="unwrapped"),
        pytest.param(SecretStr("hunter2 "), id="short"),
        pytest.param(SecretBytes(b""), id="empty"),
    ],
)
def test_rejected_secrets_are_named_by_position_only(secret: object) -> None:
    with pytest.raises(FeatureConfigurationError, match=r"redaction\.secrets") as error:
        Redaction(secrets=cast(Any, [secret]))
    assert "plain-text" not in str(error.value) and "hunter2" not in str(error.value)


def test_short_secret_is_named_by_its_position_among_unset_ones() -> None:
    with pytest.raises(
        FeatureConfigurationError, match=r"redaction\.secrets\[1\] is shorter than 8"
    ):
        Redaction(secrets=[None, SecretStr("hunter2")])


def test_secrets_stay_hidden_in_settings() -> None:
    logs = Logging(redaction=Redaction(secrets=[SecretStr("known-value")]))
    assert "known-value" not in repr(logs)
    assert logs != Logging(redaction=Redaction(secrets=[SecretStr("other-value")]))


def test_registration_rejects_plain_text_without_echoing_it() -> None:
    with pytest.raises(FeatureConfigurationError, match="register_secrets") as error:
        register_secrets(cast(Any, "sensitive-input"))
    assert "sensitive-input" not in str(error.value)


def test_composition_snapshots_mutable_inputs() -> None:
    routes = ["/health"]
    fields = {"schema_version": 1}
    extra = ["attempt"]
    keys = ["pin"]
    secrets = [SecretStr("known-value")]
    levels: dict[str, Any] = {"httpx": "INFO"}
    composition = Application(
        service="test",
        integrations=[
            Logging(
                overrides=levels,
                fields=fields,
                include_extra=extra,
                redaction=Redaction(keys=keys, secrets=secrets),
                requests=RequestLogging(exclude_success=routes),
            )
        ],
    )
    routes.clear()
    fields.clear()
    extra.clear()
    keys.clear()
    secrets.clear()
    levels.clear()
    (config,) = composition.integrations
    assert isinstance(config, Logging)
    assert config.overrides == {"httpx": "INFO"}
    assert config.fields == {"schema_version": 1}
    assert config.include_extra == ("attempt",)
    assert config.redaction.keys == ("pin",)
    assert config.redaction.secrets == (SecretStr("known-value"),)
    assert config.requests.exclude_success == ("/health",)


@pytest.mark.parametrize("option", ["level", "dependencies", "format", "stream"])
def test_referenced_option_is_read_from_its_settings(option: str) -> None:
    logs = Logging(**{option: getattr(ref(_Deployment), option)})
    with (
        pytest.raises(
            FeatureConfigurationError, match=f"logging.{option} reads _Deployment"
        ),
        logs.activate("tasks"),
    ):
        pass
    configured = logs.with_settings(lambda field: getattr(field.model, field.name))
    assert configured == Logging(**{option: getattr(_Deployment, option)})
    with pytest.raises(
        FeatureConfigurationError,
        match=f"logging.{option} from _Deployment.{option} has an invalid value",
    ):
        logs.with_settings(lambda _: "private-value")
