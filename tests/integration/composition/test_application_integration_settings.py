import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from dishka import Provider, Scope
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine

from fastapi_canon import Application, Feature, Worker, ref
from fastapi_canon.composition import WorkerProcess, server_logging
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.settings import Settings
from fastapi_canon.testing import running


class DeploymentSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_DEPLOYMENT_")

    log_level: str = "DEBUG"
    log_format: str = "console"
    database_url: SecretStr = SecretStr("sqlite://")
    echo: bool = True


settings = ref(DeploymentSettings)


def _load() -> DeploymentSettings:
    return DeploymentSettings()


def _configuration(
    load: Callable[..., Any] = _load, *, scope: Scope = Scope.APP
) -> Feature:
    provider = Provider(scope=scope)
    provider.provide(load, provides=DeploymentSettings)
    return Feature(name="configuration", providers=[provider])


async def test_application_reads_referenced_settings_once_before_logging(
    tmp_path: Path,
) -> None:
    loaded: list[DeploymentSettings] = []

    def load() -> DeploymentSettings:
        url = SecretStr(f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
        loaded.append(DeploymentSettings(database_url=url))
        return loaded[-1]

    application = Application(
        name="shop",
        features=[_configuration(load)],
        integrations=[
            Logging(level=settings.log_level, format=settings.log_format),
            Database(url=settings.database_url, engine_options={"echo": settings.echo}),
        ],
    )
    assert not application.check().has_errors
    app = application.build()
    assert loaded == []
    uvicorn = server_logging(app)
    assert uvicorn is not None
    assert uvicorn["loggers"]["uvicorn"]["level"] == logging.DEBUG  # type: ignore[index]  # Uvicorn's logging dictionary
    async with running(app) as services:
        assert logging.getLogger("fastapi_canon").level == logging.DEBUG
        engine = await services.get(AsyncEngine)
        assert engine.url.database == (tmp_path / "app.db").as_posix()
        assert engine.echo is True
    assert len(loaded) == 1


async def test_worker_keeps_referenced_logging_until_its_scope_closes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    worker = Worker(
        "jobs",
        features=[_configuration()],
        integrations=[Logging(level=settings.log_level)],
    )
    process = WorkerProcess(worker)
    logger = logging.getLogger("fastapi_canon.cli.worker")
    with process.logging():
        async with process.open():
            logger.debug("started")
        logger.debug("stopped")
    logger.debug("after")
    records = capsys.readouterr().err.splitlines()
    assert [('"service":"jobs"' in record) for record in records] == [True, True]
    assert '"event":"stopped"' in records[1]


class BrokerSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_BROKER_")

    url: str


def _load_broker() -> BrokerSettings:
    return BrokerSettings()  # type: ignore[call-arg]  # read from the environment


async def test_worker_logs_a_failed_startup_with_referenced_logging(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CANON_TEST_BROKER_URL", raising=False)
    broker = Provider(scope=Scope.APP)
    broker.provide(_load_broker, provides=BrokerSettings)
    worker = Worker(
        "jobs",
        features=[_configuration(), Feature(name="broker", providers=[broker])],
        integrations=[Logging(level=settings.log_level)],
    )
    process = WorkerProcess(worker)
    with process.logging():
        with pytest.raises(FeatureConfigurationError, match="BrokerSettings"):
            async with process.open():
                pass
        logging.getLogger("fastapi_canon.cli.worker").debug("failed")
    [record] = capsys.readouterr().err.splitlines()
    assert '"service":"jobs"' in record
    assert '"event":"failed"' in record


async def test_startup_reports_settings_beside_the_ones_logging_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CANON_TEST_DEPLOYMENT_ECHO", "private-invalid")
    monkeypatch.delenv("CANON_TEST_BROKER_URL", raising=False)
    broker = Provider(scope=Scope.APP)
    broker.provide(_load_broker, provides=BrokerSettings)
    application = Application(
        name="shop",
        features=[_configuration(), Feature(name="broker", providers=[broker])],
        integrations=[Logging(level=settings.log_level)],
    )
    with pytest.raises(FeatureConfigurationError) as error:
        async with application.container():
            pytest.fail("settings did not stop startup")
    assert str(error.value).splitlines() == [
        "Invalid settings for DeploymentSettings",
        "  CANON_TEST_DEPLOYMENT_ECHO: bool_parsing",
        "Invalid settings for BrokerSettings",
        "  CANON_TEST_BROKER_URL: missing",
    ]


@pytest.mark.parametrize(
    ("integration", "message"),
    [
        pytest.param(
            Logging(level=settings.log_level),
            "logging.level from DeploymentSettings.log_level has an invalid value",
            id="logging-level",
        ),
        pytest.param(
            Database(url=settings.log_level),
            "Database url from DeploymentSettings.log_level has an invalid value",
            id="database-url",
        ),
        pytest.param(
            Database(url=settings.echo),
            "DeploymentSettings.echo must be a string, SecretStr or URL",
            id="database-url-type",
        ),
        pytest.param(
            Database(url=settings.absent),  # type: ignore[attr-defined]  # a missing field
            "DeploymentSettings.absent is missing",
            id="missing-field",
        ),
    ],
)
async def test_invalid_referenced_value_stops_startup(
    integration: Integration, message: str
) -> None:
    def load() -> DeploymentSettings:
        return DeploymentSettings(log_level="not a level")

    application = Application(
        name="shop", features=[_configuration(load)], integrations=[integration]
    )
    assert not application.check().has_errors
    with pytest.raises(FeatureConfigurationError, match=message):
        async with running(application.build()):
            pass


async def _load_later() -> DeploymentSettings:
    return DeploymentSettings()


@pytest.mark.parametrize(
    "integration",
    [
        pytest.param(Logging(level=settings.log_level), id="logging"),
        pytest.param(Database(url=settings.database_url), id="database"),
    ],
)
@pytest.mark.parametrize(
    ("features", "message"),
    [
        pytest.param([], "requires an APP provider", id="no-provider"),
        pytest.param(
            [_configuration(scope=Scope.REQUEST)],
            "requires a cached APP provider",
            id="request-provider",
        ),
        pytest.param(
            [_configuration(_load_later)],
            "requires a cached synchronous APP provider",
            id="asynchronous-provider",
        ),
    ],
)
def test_check_rejects_unavailable_referenced_settings(
    integration: Integration, features: list[Feature], message: str
) -> None:
    application = Application(
        name="shop", features=features, integrations=[integration]
    )
    [issue] = application.check().issues
    assert issue.code == "canon.providers.E001"
    assert message in issue.message
