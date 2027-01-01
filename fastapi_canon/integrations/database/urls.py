from pydantic import SecretStr
from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError

from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.references import FieldRef


def declared_url(url: str | URL | SecretStr) -> URL | FieldRef:
    return url if isinstance(url, FieldRef) else _async_url(url)


def setting_url(field: FieldRef, value: object) -> URL:
    if not isinstance(value, (str, URL, SecretStr)):
        raise FeatureConfigurationError(
            f"Database url from {field.label} must be a string, SecretStr or URL"
        )
    try:
        return _async_url(value)
    except ConfigurationError as error:
        raise FeatureConfigurationError(
            f"Database url from {field.label}: {error}"
        ) from None
    except (ArgumentError, ValueError):
        raise FeatureConfigurationError(
            f"Database url from {field.label} has an invalid value"
        ) from None


def _async_url(url: str | URL | SecretStr) -> URL:
    if isinstance(url, SecretStr):
        url = url.get_secret_value()
    parsed = make_url(url)
    normalized = parsed.set(
        drivername=_ASYNC_DRIVERS.get(parsed.drivername, parsed.drivername)
    )
    if normalized.drivername not in {"sqlite+aiosqlite", "postgresql+asyncpg"}:
        raise ConfigurationError(
            "Database supports sqlite+aiosqlite and postgresql+asyncpg"
        )
    return normalized


_ASYNC_DRIVERS = {
    "sqlite": "sqlite+aiosqlite",
    "postgresql": "postgresql+asyncpg",
    "postgres": "postgresql+asyncpg",
    "postgresql+psycopg": "postgresql+asyncpg",
    "postgresql+psycopg2": "postgresql+asyncpg",
    "sqlite+pysqlite": "sqlite+aiosqlite",
}
