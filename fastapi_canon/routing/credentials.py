import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, TypeAliasType, get_args, get_origin, get_type_hints

from fastapi import Depends
from fastapi.security import HTTPBearer
from starlette.requests import HTTPConnection

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.references import FieldRef

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class _SecurityScheme:
    scheme_name: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        _validate_scheme_name(self.scheme_name)
        if not isinstance(self.description, str | None):
            raise ConfigurationError("description must be a string")


def _validate_scheme_name(value: object) -> None:
    if value is None:
        return
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
        raise ConfigurationError("scheme_name must be a valid OpenAPI component name")


@dataclass(frozen=True, slots=True)
class Bearer(_SecurityScheme):
    pass


@dataclass(frozen=True, slots=True)
class CookieAuth(_SecurityScheme):
    name: str


@dataclass(frozen=True, slots=True)
class ApiKeyHeader(_SecurityScheme):
    name: str


def credential_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9!#$%&'*+.^_`|~-]+", value
    ):
        raise ConfigurationError(f"{label} must be a valid cookie or header name")
    return value


def _reference(marker: CookieAuth | ApiKeyHeader | Bearer) -> FieldRef | None:
    if isinstance(marker, Bearer):
        return None
    field: object = marker.name
    if isinstance(field, FieldRef):
        return field
    credential_name(field, type(marker).__name__)
    return None


class CredentialInput:
    def __init__(
        self, name: str, denied: AnyError, marker: CookieAuth | ApiKeyHeader | Bearer
    ) -> None:
        self.name = name
        self.denied = denied
        self.marker = marker
        self.reference = _reference(marker)

    async def __call__(self, connection: HTTPConnection) -> str:
        if isinstance(self.marker, Bearer):
            credentials = await bearer_scheme(connection)
            if (
                credentials is None
                or not credentials.credentials
                or any(char.isspace() for char in credentials.credentials)
            ):
                raise self.denied.error()
            return credentials.credentials
        value = self._value(connection)
        if not value or not value.strip():
            raise self.denied.error()
        return value

    def missing(self, connection: HTTPConnection) -> bool:
        return self._value(connection) is None

    def _value(self, connection: HTTPConnection) -> str | None:
        if isinstance(self.marker, Bearer):
            return connection.headers.get("authorization")
        key = self.marker.name
        if self.reference is not None:
            key = connection.app.state.canon_credential_names[self.reference]
        if isinstance(self.marker, CookieAuth):
            return connection.cookies.get(key)
        return connection.headers.get(key)


def _credential(hint: object) -> Bearer | CookieAuth | ApiKeyHeader | None:
    while isinstance(hint, TypeAliasType):
        hint = hint.__value__
    if get_origin(hint) is not Annotated:
        return None
    base, *metadata = get_args(hint)
    for marker in metadata:
        if isinstance(marker, Bearer | CookieAuth | ApiKeyHeader):
            if base is not str or len(metadata) != 1:
                raise ConfigurationError(
                    "Use Annotated[str, credential] in @authenticated"
                )
            return marker
    return None


def authentication_inputs(
    source: Callable[..., object],
    denied: AnyError,
) -> tuple[Callable[..., object], CredentialInput | None]:
    hints = get_type_hints(source, include_extras=True)
    inputs = [
        CredentialInput(name, denied, marker)
        for name, hint in hints.items()
        if name != "return" and (marker := _credential(hint)) is not None
    ]
    if not inputs:
        return source, None
    if len(inputs) != 1:
        raise ConfigurationError("@authenticated accepts one credential")
    credential = inputs[0]
    hints[credential.name] = Annotated[str, Depends(credential)]
    return bound_check(source, hints), credential


def bound_check(
    source: Callable[..., object], hints: dict[str, Any], *args: object
) -> Callable[..., object]:
    check = partial(source, *args)
    signature = inspect.signature(check)
    parameters = [
        param.replace(annotation=hints.get(param.name, param.annotation))
        for param in signature.parameters.values()
    ]
    check.__dict__.update(
        __annotations__=hints,
        __signature__=signature.replace(parameters=parameters),
        __name__=getattr(source, "__name__", type(source).__name__),
        __qualname__=getattr(source, "__qualname__", type(source).__qualname__),
    )
    return check
