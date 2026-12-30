import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Any, TypeAliasType, get_args, get_origin, get_type_hints

from fastapi import Depends
from fastapi.security import APIKeyCookie, APIKeyHeader, HTTPBearer
from fastapi.security.base import SecurityBase
from starlette.requests import HTTPConnection

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .references import FieldRef

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class Bearer:
    pass


@dataclass(frozen=True, slots=True)
class CookieAuth:
    name: str


@dataclass(frozen=True, slots=True)
class ApiKeyHeader:
    name: str


def credential_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9!#$%&'*+.^_`|~-]+", value
    ):
        raise ConfigurationError(f"{label} must be a valid cookie or header name")
    return value


def _scheme(marker: CookieAuth | ApiKeyHeader) -> SecurityBase:
    field: object = marker.name
    if isinstance(field, FieldRef):
        name = field.name
        suffix = f"ref_{field.model.__name__}.{field.name}"
    else:
        name = credential_name(field, type(marker).__name__)
        suffix = f"name_{name}"
    suffix = re.sub(r"[^a-zA-Z0-9_-]", lambda m: f".{ord(m[0]):x}.", suffix)
    key = f"{type(marker).__name__}_{suffix}"
    factory = APIKeyCookie if isinstance(marker, CookieAuth) else APIKeyHeader
    return factory(name=name, scheme_name=key, auto_error=False)


class CredentialInput(SecurityBase):
    def __init__(
        self, name: str, denied: AnyError, marker: CookieAuth | ApiKeyHeader | Bearer
    ) -> None:
        self.name = name
        self.denied = denied
        self.marker = marker
        scheme = bearer_scheme if isinstance(marker, Bearer) else _scheme(marker)
        self.model = scheme.model
        self.scheme_name = scheme.scheme_name

    @property
    def reference(self) -> FieldRef | None:
        field: object = None if isinstance(self.marker, Bearer) else self.marker.name
        return field if isinstance(field, FieldRef) else None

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
            key = connection.app.state.canon_credential_names[self.scheme_name]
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
