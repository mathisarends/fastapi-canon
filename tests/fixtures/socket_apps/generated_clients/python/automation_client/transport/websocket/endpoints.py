from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from .internal import (
    WebSocketConnectionInfo,
    WebSocketConnectionVariable,
    WebSocketTransportDescriptor,
)


class ConnectionName(StrEnum):
    BROWSER = "browser"
    PRODUCTION = "production"
    STREAMING = "streaming"


@dataclass(frozen=True, slots=True)
class Endpoint:
    connection: ConnectionName
    url: str
    subprotocols: tuple[str, ...] = ()


_CONNECTIONS = {
    ConnectionName.BROWSER: WebSocketConnectionInfo(
        name="browser",
        url="{baseUrl}/browser/ws",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
        transport=WebSocketTransportDescriptor(
            type="websocket",
            message_encoding="json",
            options={"frameType": "text"},
        ),
    ),
    ConnectionName.PRODUCTION: WebSocketConnectionInfo(
        name="production",
        url="{baseUrl}/automation/ws",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
        transport=WebSocketTransportDescriptor(
            type="websocket",
            message_encoding="json",
            options={"frameType": "text"},
        ),
    ),
    ConnectionName.STREAMING: WebSocketConnectionInfo(
        name="streaming",
        url="{baseUrl}/browser/stream",
        variables={
            "baseUrl": WebSocketConnectionVariable(
                default="{baseUrl}",
            ),
        },
        transport=WebSocketTransportDescriptor(
            type="websocket",
            message_encoding="json",
            subprotocols=("fastapi_canon.integrations.websockets.jsonrpc",),
            options={"frameType": "text"},
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class _DeclaredEndpoint:
    """Fills the URL when a connection opens, so unused ones need no variables."""

    connection: ConnectionName
    info: WebSocketConnectionInfo
    values: Mapping[str, object]

    @property
    def url(self) -> str:
        return self.info.resolve(
            {
                name: value
                for name, value in self.values.items()
                if name in self.info.variables and value is not None
            }
        )

    @property
    def subprotocols(self) -> tuple[str, ...]:
        return self.info.transport.subprotocols if self.info.transport else ()


def endpoint(
    connection: ConnectionName, values: Mapping[str, object] | None = None
) -> Endpoint:
    """Resolve one declared connection, ignoring variables it does not declare."""
    declared = _DeclaredEndpoint(connection, _CONNECTIONS[connection], values or {})
    return Endpoint(connection, declared.url, declared.subprotocols)


def browser(
    *,
    base_url: str,
) -> Endpoint:
    return endpoint(
        ConnectionName.BROWSER,
        {
            "baseUrl": base_url,
        },
    )


def production(
    *,
    base_url: str,
) -> Endpoint:
    return endpoint(
        ConnectionName.PRODUCTION,
        {
            "baseUrl": base_url,
        },
    )


def streaming(
    *,
    base_url: str,
) -> Endpoint:
    return endpoint(
        ConnectionName.STREAMING,
        {
            "baseUrl": base_url,
        },
    )


def resolve_endpoints(
    variables: Mapping[str, object] | None = None,
    overrides: Mapping[ConnectionName, str | Endpoint] | None = None,
) -> tuple[Endpoint | _DeclaredEndpoint, ...]:
    """Describe every declared connection, then apply the caller's overrides."""
    resolved: dict[ConnectionName, Endpoint | _DeclaredEndpoint] = {
        connection: _DeclaredEndpoint(connection, info, variables or {})
        for connection, info in _CONNECTIONS.items()
    }
    for connection, override in (overrides or {}).items():
        if connection not in resolved:
            raise ValueError(f"Unknown connection {connection!r}")
        if isinstance(override, Endpoint) and override.connection != connection:
            raise ValueError(
                f"Endpoint override for {connection!r} declares {override.connection!r}"
            )
        resolved[connection] = (
            override
            if isinstance(override, Endpoint)
            else _DeclaredEndpoint(
                connection,
                replace(_CONNECTIONS[connection], url=_websocket_url(override)),
                variables or {},
            )
        )
    return tuple(resolved.values())


def _websocket_url(url: str) -> str:
    if url.startswith("https://"):
        return "wss://" + url[8:]
    if url.startswith("http://"):
        return "ws://" + url[7:]
    return url
