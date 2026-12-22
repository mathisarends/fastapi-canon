from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from fastapi_canon.websockets import (
    CanonWebSocketRouter,
    RpcEndpoint,
    RpcSocketEndpoint,
    RpcStreamEndpoint,
    WebSocketNamespace,
)
from fastapi_canon.websockets.namespace import declare_socket


class MountableDefinition(Protocol):
    @property
    def endpoints(
        self,
    ) -> tuple[RpcEndpoint[Any] | RpcStreamEndpoint[Any] | RpcSocketEndpoint[Any], ...]:
        """Return the endpoints the definition declares."""

    def freeze(self) -> object:
        """Materialize the definition before its endpoints are mounted."""


def router_for(definition: MountableDefinition, **options: Any) -> CanonWebSocketRouter:
    router = CanonWebSocketRouter(**options)
    definition.freeze()
    for endpoint in definition.endpoints:
        router.mount(endpoint)
    return router


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )


def socket_of[Handler: Callable[..., Any]](
    channel: WebSocketNamespace, name: str | None = None, /, **options: Any
) -> Callable[[Handler], Handler]:
    def decorate(handler: Handler) -> Handler:
        declare_socket(channel, handler, name=name, **options)
        return handler

    return decorate
