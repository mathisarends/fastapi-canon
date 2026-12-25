import re
from collections.abc import Iterable
from inspect import iscoroutinefunction
from typing import Any

from fastapi_canon.errors import FeatureConfigurationError


def validate_auth(auth: object, auth_factory: object) -> None:
    if auth is not None and auth_factory is not None:
        raise FeatureConfigurationError("Choose MCP auth or auth_factory, not both")


def validate_factories(*, auth_factory: object, middleware_factory: object) -> None:
    factories = (
        ("auth_factory", auth_factory),
        ("middleware_factory", middleware_factory),
    )
    for parameter, factory in factories:
        if factory is not None and not _is_synchronous(factory):
            raise FeatureConfigurationError(
                f"MCP {parameter} must be a synchronous callable or None"
            )


def validate_flags(*, stateless_http: object, mask_error_details: object) -> None:
    flags = (
        ("stateless_http", stateless_http),
        ("mask_error_details", mask_error_details),
    )
    for parameter, value in flags:
        if value is not None and not isinstance(value, bool):
            raise FeatureConfigurationError(f"MCP {parameter} must be a bool or None")


def validate_texts(
    *, name: object, instructions: object, version: object, website_url: object
) -> None:
    texts = (
        ("name", name),
        ("instructions", instructions),
        ("version", version),
        ("website_url", website_url),
    )
    for parameter, value in texts:
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise FeatureConfigurationError(
                f"MCP {parameter} must be a non-empty string or None"
            )


def _is_synchronous(factory: object) -> bool:
    return callable(factory) and not (
        iscoroutinefunction(factory) or iscoroutinefunction(type(factory).__call__)
    )


def middleware_items(middleware: Iterable[Any]) -> tuple[Any, ...]:
    items = tuple(middleware)
    if not items:
        return items
    from fastmcp.server.middleware import Middleware  # noqa: PLC0415 -- load the optional dependency only when used

    if any(not isinstance(item, Middleware) for item in items):
        raise FeatureConfigurationError(
            "MCP middleware must contain Middleware instances"
        )
    return items


def validate_request_state_security(security: object) -> None:
    if security is None:
        return
    from mcp.server.request_state import RequestStateSecurity  # noqa: PLC0415 -- load the optional dependency only when used

    if not isinstance(security, RequestStateSecurity):
        raise FeatureConfigurationError(
            "MCP request_state_security must be a RequestStateSecurity or None"
        )


def validate_cache(ttl: Any, scope: Any) -> None:
    valid_ttl = isinstance(ttl, int) and not isinstance(ttl, bool) and ttl > 0
    if ttl is not None and not valid_ttl:
        raise FeatureConfigurationError(
            "MCP cache_ttl_seconds must be a positive number of seconds or None"
        )
    if scope not in (None, "public", "private"):
        raise FeatureConfigurationError(
            "MCP cache_scope must be 'public', 'private' or None"
        )
    if scope is not None and ttl is None:
        raise FeatureConfigurationError("MCP cache_scope requires cache_ttl_seconds")


def extension_items(extensions: Iterable[Any]) -> tuple[Any, ...]:
    items = tuple(extensions)
    if not items:
        return items
    from fastmcp.server.extensions import ServerExtension  # noqa: PLC0415 -- load the optional dependency only when used

    if any(not isinstance(item, ServerExtension) for item in items):
        raise FeatureConfigurationError(
            "MCP extensions must contain ServerExtension instances"
        )
    return items


def icon_items(icons: Iterable[Any]) -> tuple[Any, ...]:
    items = tuple(icons)
    if not items:
        return items
    from mcp.types import Icon  # noqa: PLC0415 -- load the optional dependency only when used

    if any(not isinstance(item, Icon) for item in items):
        raise FeatureConfigurationError("MCP icons must contain Icon instances")
    return items


def endpoint_path(path: str) -> str:
    absolute = isinstance(path, str) and path.startswith("/")
    if not absolute or path == "/" or _has_invalid_segments(path):
        raise FeatureConfigurationError(
            "MCP path must be an absolute non-root URL path"
        )
    return path.rstrip("/")


def validate_namespace(namespace: object) -> None:
    if not isinstance(namespace, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", namespace):
        raise FeatureConfigurationError(
            "MCP namespace must contain only letters, digits, underscores or hyphens"
        )


def validate_server(server: object) -> None:
    try:
        from fastmcp import FastMCP  # noqa: PLC0415 -- load the optional dependency only when used
    except ModuleNotFoundError as error:
        if error.name != "fastmcp":
            raise
        raise FeatureConfigurationError(
            "Install fastapi-canon[mcp] to mount MCP servers"
        ) from error
    if not isinstance(server, FastMCP):
        raise FeatureConfigurationError("MCP server must be a FastMCP instance")


def _has_invalid_segments(path: str) -> bool:
    return (
        any(c.isspace() or c in "?#\\" for c in path)
        or "//" in path
        or any(part in {".", ".."} for part in path.split("/"))
    )
