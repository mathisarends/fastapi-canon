from pydantic_settings import SettingsConfigDict

from fastapi_canon.integrations.settings import Settings


class DatabaseSettings(Settings):
    model_config = SettingsConfigDict(
        env_prefix="DATABASE_",
        env_file=("local.env", ".env"),
        extra="ignore",
    )

    url: str
