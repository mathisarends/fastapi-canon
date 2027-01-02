from typing import TYPE_CHECKING, ClassVar, Self

from pydantic import model_validator

from fastapi_canon.errors import ConfigurationError, MissingDependencyError
from fastapi_canon.logging.literals import register_secrets

try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ModuleNotFoundError as error:
    if error.name != "pydantic_settings":
        raise
    raise MissingDependencyError(
        "Install fastapi-canon[settings] to use Settings", name=error.name
    ) from error


if TYPE_CHECKING:

    class _BodyConfigured(BaseSettings):
        def __init_subclass__(cls) -> None: ...

else:

    class _BodyConfiguredMeta(type(BaseSettings)):
        def __new__(
            mcs,
            name: str,
            bases: tuple[type, ...],
            namespace: dict[str, object],
            **options: object,
        ) -> type:
            if config := options.keys() & SettingsConfigDict.__optional_keys__:
                arguments = ", ".join(f"{key}=..." for key in sorted(config))
                raise ConfigurationError(
                    f"{name}: set model_config = SettingsConfigDict({arguments}) "
                    "in the class body instead of class keywords"
                )
            return super().__new__(mcs, name, bases, namespace, **options)

    class _BodyConfigured(BaseSettings, metaclass=_BodyConfiguredMeta):
        pass


class Settings(_BodyConfigured):
    __canon_settings__: ClassVar[bool] = True
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    @model_validator(mode="after")
    def _register_log_secrets(self) -> Self:
        register_secrets(self)
        return self
