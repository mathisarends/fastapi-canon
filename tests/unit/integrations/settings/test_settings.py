from types import new_class
from typing import ClassVar, Self

import pytest
from pydantic import BaseModel, SecretBytes, SecretStr, ValidationError
from pydantic_settings import SettingsConfigDict

from fastapi_canon.errors import ConfigurationError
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


@pytest.mark.parametrize("base", [Settings, ServiceSettings])
def test_class_keywords_cannot_set_model_config(base: type[Settings]) -> None:
    options = {"extra": "ignore", "env_file": ".env"}
    with pytest.raises(
        ConfigurationError,
        match=r"Hue: .*SettingsConfigDict\(env_file=\.\.\., extra=\.\.\.\)",
    ):
        new_class("Hue", (base,), options)


def test_settings_forward_custom_class_keywords() -> None:
    class Sectioned(Settings):
        section: ClassVar[str]

        def __init_subclass__(cls, *, section: str) -> None:
            super().__init_subclass__()
            cls.section = section

    class Hue(Sectioned, section="hue"):
        model_config = SettingsConfigDict(extra="ignore")

    assert Hue.section == "hue"
    assert Hue.model_config.get("extra") == "ignore"


def test_invalid_settings_hide_input_in_validation_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_BROKER_API_KEY", "invalid-settings-value")
    monkeypatch.delenv("CANON_TEST_BROKER_CREDENTIALS", raising=False)
    with pytest.raises(ValidationError, match="credentials") as error:
        BrokerSettings.from_environment()
    assert "invalid-settings-value" not in str(error.value)
