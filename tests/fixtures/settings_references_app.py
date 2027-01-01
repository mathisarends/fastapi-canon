from typing import Literal

from dishka import Provider, Scope, provide
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from fastapi_canon import Application, Feature, Worker, ref
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.logging import Logging
from fastapi_canon.integrations.settings import Settings


class AppSettings(Settings):
    model_config = SettingsConfigDict(env_prefix="CANON_TEST_APP_")

    log_level: Literal["DEBUG", "INFO", "WARNING"]
    database_url: SecretStr
    echo: bool = False


class SettingsProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> AppSettings:
        return AppSettings()


settings = ref(AppSettings)
configuration = Feature(name="configuration", providers=[SettingsProvider])
integrations = [
    Logging(level=settings.log_level),
    Database(url=settings.database_url, engine_options={"echo": settings.echo}),
]
application = Application(
    name="referenced", features=[configuration], integrations=integrations
)
worker = Worker(
    "referenced-worker", features=[configuration], integrations=integrations
)
