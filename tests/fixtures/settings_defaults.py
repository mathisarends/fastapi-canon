from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal

from dishka import Provider, Scope
from pydantic import (
    BaseModel,
    Field,
    HttpUrl,
    Json,
    PostgresDsn,
    SecretStr,
    field_validator,
)
from pydantic_settings import ForceDecode, NoDecode, SettingsConfigDict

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


@dataclass(frozen=True)
class Window:
    start: int = 9
    end: int = 17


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
    debug: bool = True
    ratio: Decimal = Decimal("0.10")
    ports: tuple[int, ...] | None = (80, 443)
    limits: Mapping[str, int] = {"read": 10}
    replicas: tuple[Server, ...] = (Server(tags=["replica"]),)
    window: Window = Window()


type Separated[T] = Annotated[tuple[T, ...], NoDecode]
type Hosts = Separated[str]


def _split(value: object) -> object:
    return tuple(value.split(",")) if isinstance(value, str) else value


class NoDecodeSettings(Settings):
    worker_urls: Annotated[tuple[str, ...], NoDecode] = ("http://a", "http://b")
    hosts: Hosts = ("a", "b")
    window: Annotated[Window, NoDecode] = Window()
    mixed: Annotated[tuple[str, ...] | str, NoDecode] = "a"
    region: Annotated[str, NoDecode] = "eu"
    limits: Annotated[Json[tuple[int, ...]], NoDecode] = Field(
        default=(1, 2), validate_default=False
    )
    optional: Annotated[tuple[str, ...], NoDecode] | None = ("a", "b")

    _split_hosts = field_validator("worker_urls", "hosts", mode="before")(_split)


class DecodingDisabledSettings(Settings):
    model_config = SettingsConfigDict(enable_decoding=False)

    required: tuple[str, ...]
    worker_urls: tuple[str, ...] = ("http://a", "http://b")
    server: Server = Server()
    region: str = "eu"
    timeout: float = 10
    ports: Annotated[tuple[int, ...], ForceDecode] = (80, 443)
    limits: Json[tuple[int, ...]] | None = Field(default=(1, 2), validate_default=False)
    payload: Json = Field(default={"a": 1}, validate_default=False)

    _split_urls = field_validator("required", "worker_urls", mode="before")(_split)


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
no_decode = _application(NoDecodeSettings)
decoding_disabled = _application(DecodingDisabledSettings)
hidden = _application(HiddenSettings)
