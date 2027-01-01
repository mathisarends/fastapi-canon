from dataclasses import dataclass

from fastapi_canon.errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class Resume:
    after: str | None = None


@dataclass(frozen=True, slots=True)
class Resumable[T]:
    data: T
    cursor: str

    def __post_init__(self) -> None:
        if not valid_cursor(self.cursor):
            raise ConfigurationError("Use a nonempty visible ASCII cursor")


def valid_cursor(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and all("!" <= char <= "~" for char in value)
    )


def resume_parameter(names: tuple[str, ...], *, resumable: bool) -> str | None:
    if len(names) != int(resumable):
        raise ConfigurationError(
            "Declare one Inject[Resume] together with Resumable[T]"
        )
    return names[0] if names else None
