from datetime import timedelta
from enum import Enum
from pathlib import Path
from typing import Literal

from dishka import Provider, Scope
from pydantic import BaseModel, Field, HttpUrl, PostgresDsn, SecretStr

from fastapi_canon import Application, Feature
from fastapi_canon.integrations.settings import Settings


class AppSettings(Settings):
    mode: Literal["lax", "strict"] = "lax"
    region: str | None = "eu"
    data_dir: Path = Path("data")
    api_url: HttpUrl = HttpUrl("https://example.com")
    timeout: float = 10
    redis_url: str = "redis://localhost:6379/0"


class Level(Enum):
    LOW = "low"
    HIGH = "very high"


class Server(BaseModel):
    host: str = Field(default="localhost", validation_alias="hostName")
    token: SecretStr = SecretStr("private-token")
    tags: list[str] = Field(default_factory=lambda: ["generated"])


class RichSettings(Settings):
    level: Level = Level.HIGH
    retries: int | Literal["auto"] = "auto"
    visibility: Literal["secret"] | None = "secret"
    logs: Path = Path("var") / "log"
    banner: str = 'C:\\new "line"\r\nit\'s # $5\n'
    callback: str = "http://localhost:8080/@user"
    price: str = "$5 'net' \\n"
    interval: timedelta = timedelta(seconds=10)
    origins: frozenset[str] = frozenset({"b", "a"})
    server: Server = Server()


class HiddenSettings(Settings):
    database: PostgresDsn = PostgresDsn("postgresql://user:hunter2@localhost/db")
    replicas: tuple[str, ...] = ("redis://:hunter2@localhost",)
    legacy: str = "postgresql://user:hunter2/#@localhost/db"
    salt: bytes = b"\xff"
    template: str = "${HOME}/data"
    server: Server = Server(token=SecretStr("hunter2"))
    token: SecretStr | None = SecretStr("hunter2")
    internal: Path = Field(default=Path("hunter2"), repr=False)
    generated: Path = Field(default_factory=lambda: Path("hunter2"))
    missing: int | None = None


def _application(settings: type[Settings]) -> Application:
    provider = Provider(scope=Scope.APP)
    provider.provide(lambda: settings(), provides=settings)
    return Application(features=[Feature(name="defaults", providers=[provider])])


simple = _application(AppSettings)
rich = _application(RichSettings)
hidden = _application(HiddenSettings)
