from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from typing import Self

import pytest
from dishka import AnyOf, Provider, Scope, provide
from pydantic import BaseModel, Field, model_validator
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, SettingsConfigDict

from fastapi_canon import Application, Feature, Worker
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.settings import Settings
from fastapi_canon.testing import running


class QueueSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_QUEUE_")
    capacity: int


@pytest.mark.parametrize("worker", [False, True])
async def test_settings_resolve_once_before_feature_startup(worker: bool) -> None:
    events: list[str] = []

    async def load() -> QueueSettings:
        events.append("settings")
        return QueueSettings(capacity=5)

    @asynccontextmanager
    async def lifespan() -> AsyncIterator[None]:
        events.append("start")
        yield

    provider = Provider(scope=Scope.APP)
    provider.provide(load)
    feature = Feature(name="queue", providers=[provider], lifespan=lifespan)
    application = Application(features=[feature])
    assert not application.check().has_errors
    target = Worker("jobs", features=[feature]) if worker else application.build()
    assert events == []
    async with running(target) as services:
        assert events == ["settings", "start"]
        assert (await services.get(QueueSettings)).capacity == 5
    assert events == ["settings", "start"]


async def test_failed_startup_closes_settings_dependencies_and_hides_secrets() -> None:
    events: list[str] = []

    async def connection() -> AsyncIterator[str]:
        try:
            yield "private-value"
        finally:
            events.append("closed")

    def load(secret: str) -> QueueSettings:
        raise RuntimeError(secret)

    provider = Provider(scope=Scope.APP, component="queue")
    provider.provide(connection)
    provider.provide(load)
    application = Application(features=[Feature(name="queue", providers=[provider])])
    with pytest.raises(FeatureConfigurationError, match="QueueSettings") as error:
        async with application.container():
            pytest.fail("settings did not stop startup")
    assert "private-value" not in str(error.value)
    assert events == ["closed"]


async def test_override_supplies_settings_before_startup() -> None:
    original = Provider(scope=Scope.APP)
    original.provide(lambda: pytest.fail("overridden"), provides=QueueSettings)
    override = Provider(scope=Scope.APP)
    override.provide(lambda: QueueSettings(capacity=4), provides=QueueSettings)
    application = Application(features=[Feature(name="queue", providers=[original])])
    async with application.override(override).container() as container:
        assert (await container.get(QueueSettings)).capacity == 4


async def test_invalid_override_result_stops_startup() -> None:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: None, provides=QueueSettings)
    application = Application(features=[Feature(name="queue", providers=[provider])])
    with pytest.raises(FeatureConfigurationError, match="must return QueueSettings"):
        async with running(application.build()):
            pytest.fail("invalid result was accepted")


class RelaySettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_RELAY_", extra="forbid")

    url: str = "turn:relay.test"
    secret: str = ""

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if not self.secret:
            raise PydanticCustomError("relay_incomplete", "Set the relay secret")
        if self.secret == self.url:
            raise ValueError(f"{self.secret} repeats the URL")
        return self


class PoolSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_POOL_")

    size: int


def _pool(queue: QueueSettings) -> PoolSettings:
    return PoolSettings(size=queue.capacity)


async def test_startup_reports_every_invalid_settings_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CANON_TEST_QUEUE_CAPACITY", raising=False)
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: RelaySettings(), provides=RelaySettings)
    provider.provide(lambda: QueueSettings(), provides=QueueSettings)
    provider.provide(_pool)
    application = Application(features=[Feature(name="queue", providers=[provider])])
    with pytest.raises(FeatureConfigurationError) as error:
        async with application.container():
            pytest.fail("settings did not stop startup")
    assert str(error.value) == (
        "Invalid settings for RelaySettings\n  relay_incomplete\n"
        "Invalid settings for QueueSettings\n  CANON_TEST_QUEUE_CAPACITY: missing\n"
        "Invalid settings for PoolSettings\n  QueueSettings.capacity: missing"
    )


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        pytest.param(
            {"url": "private-value", "secret": "private-value"},
            "value_error",
            id="validator-text",
        ),
        pytest.param(
            {"secret": "private-value", "sercet": "private-value"},
            "sercet: extra_forbidden",
            id="unknown-key",
        ),
    ],
)
async def test_invalid_settings_name_the_failure_without_values(
    values: dict[str, str], reason: str
) -> None:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: RelaySettings(**values), provides=RelaySettings)
    application = Application(features=[Feature(name="relay", providers=[provider])])
    with pytest.raises(FeatureConfigurationError) as error:
        async with application.container():
            pytest.fail("settings did not stop startup")
    assert str(error.value) == f"Invalid settings for RelaySettings\n  {reason}"


@pytest.mark.parametrize(
    ("scope", "cache"),
    [
        pytest.param(Scope.APP, False, id="uncached"),
        pytest.param(Scope.REQUEST, True, id="request"),
    ],
)
def test_settings_require_cached_app_provider(scope: Scope, cache: bool) -> None:
    provider = Provider(scope=scope)
    provider.provide(
        lambda: QueueSettings(capacity=1), provides=QueueSettings, cache=cache
    )
    application = Application(features=[Feature(name="queue", providers=[provider])])
    assert any("cached APP" in issue.message for issue in application.check().issues)


class OtherSettings(Settings):
    name: str = Field(validation_alias="CANON_TEST_QUEUE_CAPACITY")


def test_conflicting_declarations_fail_without_resolving_providers() -> None:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: pytest.fail("resolved"), provides=QueueSettings)
    provider.provide(lambda: pytest.fail("resolved"), provides=OtherSettings)
    application = Application(features=[Feature(name="queue", providers=[provider])])
    with pytest.raises(FeatureConfigurationError) as error:
        application.build()
    assert str(error.value) == (
        "canon.providers.E001: Conflicting settings declarations for "
        "CANON_TEST_QUEUE_CAPACITY: QueueSettings.capacity is required (int) but "
        "OtherSettings.name is required (str).\n"
        "Hint: Declare both fields alike. Declare an inherited field again in the "
        "subclass and keep its alias."
    )


class FirstRegion(Settings):
    region: str = Field(default="private-eu", validation_alias="CANON_TEST_REGION")


class SecondRegion(Settings):
    area: str = Field(default="private-us", validation_alias="CANON_TEST_REGION")


def test_conflicting_defaults_are_named_without_values() -> None:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: FirstRegion(), provides=FirstRegion)
    provider.provide(lambda: SecondRegion(), provides=SecondRegion)
    application = Application(features=[Feature(name="region", providers=[provider])])
    (issue,) = application.check().issues
    assert issue.message.endswith(
        "FirstRegion.region and SecondRegion.area have different defaults."
    )
    assert "private" not in issue.message + issue.hint


class LeaseSettings(BaseModel):
    ttl: int


class EnvironmentLeaseSettings(LeaseSettings, Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_LEASE_")


class VendorSettings(BaseSettings):
    region: str = "eu"


class LeaseProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> AnyOf[EnvironmentLeaseSettings, LeaseSettings]:
        return EnvironmentLeaseSettings()


leases = Application(features=[Feature(name="leases", providers=[LeaseProvider])])


def _hidden() -> LeaseSettings:
    return EnvironmentLeaseSettings(ttl=pytest.fail("resolved"))


def _fixed() -> LeaseSettings:
    return LeaseSettings(ttl=4)


def _unchanged(settings: LeaseSettings) -> LeaseSettings:
    return settings


def _lease_provider(source: Callable[[], LeaseSettings]) -> Provider:
    provider = Provider(scope=Scope.APP)
    provider.provide(source, provides=LeaseSettings)
    return provider


def _decorated(source: Callable[[], LeaseSettings]) -> Provider:
    provider = _lease_provider(source)
    provider.decorate(_unchanged)
    return provider


@pytest.mark.parametrize("bind", [_lease_provider, _decorated])
def test_settings_returned_as_their_base_class_fail_without_resolving(
    bind: Callable[[Callable[[], LeaseSettings]], Provider],
) -> None:
    feature = Feature(name="leases", providers=[bind(_hidden)])
    (issue,) = Application(features=[feature]).check().issues
    assert issue.message == (
        "LeaseSettings is bound directly, but its provider uses "
        "EnvironmentLeaseSettings, which reads the environment."
    )
    assert issue.hint == (
        "Provide AnyOf[EnvironmentLeaseSettings, LeaseSettings]. For fixed values, "
        "bind LeaseSettings in a provider that does not use EnvironmentLeaseSettings."
    )


@pytest.mark.parametrize("bind", [_lease_provider, _decorated])
async def test_fixed_values_pass_beside_an_unused_settings_class(
    bind: Callable[[Callable[[], LeaseSettings]], Provider],
) -> None:
    application = Application(
        features=[Feature(name="leases", providers=[bind(_fixed)])]
    )
    assert not application.check().has_errors
    async with application.container() as container:
        assert (await container.get(LeaseSettings)).ttl == 4


def _vendor_application(model: type) -> Application:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: pytest.fail("resolved"), provides=model)
    return Application(features=[Feature(name="vendor", providers=[provider])])


def test_plain_settings_of_the_project_ask_for_the_canon_base() -> None:
    (issue,) = _vendor_application(VendorSettings).check().issues
    assert issue.message == (
        "VendorSettings reads the environment without Canon settings."
    )
    assert issue.hint == "Inherit from fastapi_canon.integrations.settings.Settings."


def test_plain_settings_of_an_installed_package_ask_for_a_subclass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = tmp_path / "site-packages"
    installed.mkdir()
    (installed / "canon_test_vendor.py").write_text(
        "from pydantic_settings import BaseSettings\n"
        "class VendorCredentials(BaseSettings):\n"
        "    client_id: str | None = None\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(installed)
    vendor = import_module("canon_test_vendor")
    (issue,) = _vendor_application(vendor.VendorCredentials).check().issues
    assert issue.hint == (
        "Declare class EnvironmentVendorCredentials(Settings, VendorCredentials) with "
        "Settings from fastapi_canon.integrations.settings and provide "
        "AnyOf[EnvironmentVendorCredentials, VendorCredentials]."
    )


class VendorAccount(BaseSettings):
    client_id: str | None = Field(default=None, validation_alias="CANON_TEST_CLIENT_ID")


class AuthSettings(Settings):
    canon_test_client_id: str


class InheritedAccount(Settings, VendorAccount):
    pass


class AlignedAccount(Settings, VendorAccount):
    client_id: str = Field(validation_alias="CANON_TEST_CLIENT_ID")


def _account_application(model: type) -> Application:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: pytest.fail("resolved"), provides=AuthSettings)
    provider.provide(
        lambda: pytest.fail("resolved"), provides=AnyOf[model, VendorAccount]
    )
    return Application(features=[Feature(name="auth", providers=[provider])])


def test_shared_variables_must_be_declared_alike_in_the_subclass() -> None:
    (issue,) = _account_application(InheritedAccount).check().issues
    assert "AuthSettings.canon_test_client_id is required (str)" in issue.message
    assert "InheritedAccount.client_id is optional" in issue.message
    assert "Dishka" not in issue.hint
    assert not _account_application(AlignedAccount).check().has_errors


async def test_settings_behind_a_base_class_fail_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CANON_TEST_LEASE_TTL", raising=False)
    assert not leases.check().has_errors
    with pytest.raises(
        FeatureConfigurationError,
        match=r"EnvironmentLeaseSettings\n  CANON_TEST_LEASE_TTL: missing",
    ):
        async with leases.container():
            pytest.fail("settings did not stop startup")
    monkeypatch.setenv("CANON_TEST_LEASE_TTL", "3")
    async with leases.container() as container:
        assert (await container.get(LeaseSettings)).ttl == 3


async def test_override_of_settings_reaches_the_base_class() -> None:
    override = Provider(scope=Scope.APP)
    override.provide(
        lambda: EnvironmentLeaseSettings(ttl=30), provides=EnvironmentLeaseSettings
    )
    async with leases.override(override).container() as container:
        assert (await container.get(LeaseSettings)).ttl == 30
