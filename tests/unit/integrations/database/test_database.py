import pytest
from pydantic import SecretStr

from fastapi_canon import ref
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations.database import Database


class _Deployment:
    url = SecretStr("sqlite://")
    isolation_level = "SERIALIZABLE"


settings = ref(_Deployment)


async def test_secret_url_opens_an_engine() -> None:
    async with Database(url=SecretStr("sqlite://")).open_engine() as engine:
        assert engine.url.drivername == "sqlite+aiosqlite"


async def test_referenced_url_waits_for_its_settings() -> None:
    database = Database(url=settings.url)
    with pytest.raises(ConfigurationError, match="Database reads _Deployment"):
        async with database.open_engine():
            pass
    async with database.with_settings(
        lambda field: getattr(field.model, field.name)
    ).open_engine() as engine:
        assert engine.url.drivername == "sqlite+aiosqlite"


def test_referenced_options_follow_the_rules_for_literal_options() -> None:
    database = Database(
        url=settings.url,
        engine_options={"isolation_level": settings.isolation_level},
    )
    with pytest.raises(ConfigurationError, match="omit isolation_level"):
        database.with_settings(lambda field: getattr(field.model, field.name))
