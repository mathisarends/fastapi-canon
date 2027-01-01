from typing import ClassVar, Self

from pydantic import model_validator

from fastapi_canon.errors import MissingDependencyError
from fastapi_canon.logging.literals import register_secrets

try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ModuleNotFoundError as error:
    if error.name != "pydantic_settings":
        raise
    raise MissingDependencyError(
        "Install fastapi-canon[settings] to use Settings", name=error.name
    ) from error


class Settings(BaseSettings):
    __canon_settings__: ClassVar[bool] = True
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    @model_validator(mode="after")
    def _register_log_secrets(self) -> Self:
        register_secrets(self)
        return self
