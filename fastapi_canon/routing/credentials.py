import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, get_type_hints

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .injection import injected_dependency

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class BearerToken:
    value: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class BearerInput:
    name: str
    denied: AnyError

    def __call__(
        self,
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
        ],
    ) -> BearerToken:
        if (
            credentials is None
            or not credentials.credentials
            or any(char.isspace() for char in credentials.credentials)
        ):
            raise self.denied.error()
        return BearerToken(credentials.credentials)

    async def read(self, connection: HTTPConnection) -> BearerToken:
        credentials = await bearer_scheme(connection)
        return self(credentials)


def authentication_inputs(
    source: Callable[..., object],
    denied: AnyError,
) -> tuple[Callable[..., object], BearerInput | None]:
    hints = get_type_hints(source, include_extras=True)
    names = [
        name
        for name, hint in hints.items()
        if name != "return" and injected_dependency(hint) is BearerToken
    ]
    if not names:
        return source, None
    if len(names) != 1:
        raise ConfigurationError("@authenticated accepts one Inject[BearerToken]")
    bearer = BearerInput(names[0], denied)
    hints[bearer.name] = Annotated[BearerToken, Depends(bearer)]
    return bound_check(source, hints), bearer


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
        __name__=source.__name__,
        __qualname__=source.__qualname__,
    )
    return check
