from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from fastapi_canon.integrations.base import McpIntegration
from fastapi_canon.routing import Gate, Requirements, gate_steps

from .validation import (
    endpoint_path,
    extension_items,
    icon_items,
    middleware_items,
    validate_auth,
    validate_cache,
    validate_factories,
    validate_flags,
    validate_namespace,
    validate_request_state_security,
    validate_server,
    validate_texts,
)

if TYPE_CHECKING:
    from dishka import AsyncContainer
    from fastmcp import FastMCP
    from fastmcp.server.auth import AuthProvider
    from fastmcp.server.extensions import ServerExtension
    from fastmcp.server.middleware import Middleware
    from key_value.aio.protocols import AsyncKeyValue
    from mcp.server.request_state import RequestStateSecurity
    from mcp.types import Icon


@dataclass(frozen=True, slots=True, kw_only=True)
class McpOptions(McpIntegration):
    name: str | None = None
    path: str = "/mcp"
    auth: AuthProvider | None = None
    stateless_http: bool | None = None
    mask_error_details: bool | None = None
    middleware: tuple[Middleware, ...] = ()
    auth_factory: Callable[[AsyncContainer], AuthProvider] | None = None
    middleware_factory: Callable[[AsyncContainer], Sequence[Middleware]] | None = None
    request_state_security: RequestStateSecurity | None = None
    session_state_store: AsyncKeyValue | None = None
    cache_ttl_seconds: int | None = None
    cache_scope: Literal["public", "private"] | None = None
    extensions: tuple[ServerExtension, ...] = ()
    instructions: str | None = None
    version: str | None = None
    icons: tuple[Icon, ...] = ()
    website_url: str | None = None

    def __post_init__(self) -> None:
        validate_auth(self.auth, self.auth_factory)
        validate_factories(
            auth_factory=self.auth_factory,
            middleware_factory=self.middleware_factory,
        )
        validate_flags(
            stateless_http=self.stateless_http,
            mask_error_details=self.mask_error_details,
        )
        object.__setattr__(self, "middleware", middleware_items(self.middleware))
        validate_request_state_security(self.request_state_security)
        validate_cache(self.cache_ttl_seconds, self.cache_scope)
        object.__setattr__(self, "extensions", extension_items(self.extensions))
        validate_texts(
            name=self.name,
            instructions=self.instructions,
            version=self.version,
            website_url=self.website_url,
        )
        object.__setattr__(self, "icons", icon_items(self.icons))
        object.__setattr__(self, "path", endpoint_path(self.path))


@dataclass(frozen=True, slots=True, kw_only=True)
class MountOptions:
    server: FastMCP
    namespace: str
    requires: Requirements = ()

    def __post_init__(self) -> None:
        validate_namespace(self.namespace)
        validate_server(self.server)
        gate_steps(self.requires)
        if not isinstance(self.requires, Gate):
            object.__setattr__(self, "requires", tuple(self.requires))
