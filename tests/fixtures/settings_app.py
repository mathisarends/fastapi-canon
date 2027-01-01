from dishka import Provider, Scope, provide
from pydantic import AliasChoices, Field, PositiveInt, SecretStr
from pydantic_settings import SettingsConfigDict

from fastapi_canon import Application, Feature, Worker
from fastapi_canon.integrations.settings import Settings


class DatabaseSettings(Settings):
    model_config = SettingsConfigDict(
        env_prefix="CANON_TEST_DB_", env_file=".env", extra="ignore"
    )

    url: SecretStr = Field(description="Connection URL")
    pool_size: PositiveInt = 10
    echo: bool = False
    region: str = Field(default="eu-central-1", validation_alias="CANON_TEST_REGION")
    token: SecretStr = SecretStr("private-default")
    label: str = Field(default_factory=lambda: "generated-label")


class DatabaseProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> DatabaseSettings:
        return DatabaseSettings()

    @provide(scope=Scope.APP)
    def service(self, settings: DatabaseSettings) -> str:
        raise RuntimeError("unrelated service started")


database = Feature(name="database", providers=[DatabaseProvider])
application = Application(features=[database])
worker = Worker("worker", features=[database])


class ServiceSettings(Settings):
    model_config = SettingsConfigDict(case_sensitive=True, env_prefix="Service_")

    port: int = Field(validation_alias=AliasChoices("PrimaryPort", "LegacyPort"))
    title: str = Field(default="Joe's Shop", description="Service\ntitle")


def create_service() -> Application:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: ServiceSettings(), provides=ServiceSettings)
    return Application(features=[Feature(name="service", providers=[provider])])
