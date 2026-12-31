from typing import Self

import pytest
from pydantic import BaseModel, SecretBytes, SecretStr, ValidationError
from pydantic_settings import SettingsConfigDict

from fastapi_canon.integrations.logging import Redaction
from fastapi_canon.integrations.settings import Settings


class ServiceSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_BROKER_")

    @classmethod
    def from_environment(cls) -> Self:
        return cls()


class Credentials(BaseModel):
    signing: SecretBytes


class BrokerSettings(ServiceSettings):
    api_key: SecretStr
    credentials: Credentials
    region: str


def test_inherited_settings_register_only_wrapped_environment_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redact = Redaction().processor()
    monkeypatch.setenv("CANON_TEST_BROKER_API_KEY", "environment-key")
    monkeypatch.setenv(
        "CANON_TEST_BROKER_CREDENTIALS", '{"signing":"nested-signature"}'
    )
    monkeypatch.setenv("CANON_TEST_BROKER_REGION", "eu-central")

    settings = BrokerSettings.from_environment()
    event = {
        "event": settings.region,
        "detail": settings.api_key.get_secret_value(),
        "payload": settings.credentials.signing.get_secret_value().decode(),
    }
    assert redact(None, "info", event) == {
        "event": "eu-central",
        "detail": "[REDACTED]",
        "payload": "[REDACTED]",
    }


def test_invalid_settings_hide_input_in_validation_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_BROKER_API_KEY", "invalid-settings-value")
    monkeypatch.delenv("CANON_TEST_BROKER_CREDENTIALS", raising=False)
    with pytest.raises(ValidationError, match="credentials") as error:
        BrokerSettings.from_environment()
    assert "invalid-settings-value" not in str(error.value)
