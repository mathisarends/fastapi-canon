from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import TYPE_CHECKING, Any

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI, Request
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext
from starlette.routing import Match
from starlette.types import Lifespan, Scope

from fastapi_canon.errors import FeatureConfigurationError

from .component_validation import ComponentValidation
from .configuration import MOUNTED_ENDPOINT_PATH
from .dependencies import application_container, operation_scope

if TYPE_CHECKING:
    from starlette.routing import Route

    from .configuration import McpRuntime
    from .operations import OperationSource
    from .options import McpOptions, MountOptions


def prepare_endpoint(
    name: str,
    options: McpOptions,
    *,
    app: FastAPI,
    container: AsyncContainer | None,
    configuration: McpRuntime,
) -> FastMCP:
    server = FastMCP(
        name,
        options.instructions,
        version=options.version,
        icons=list(options.icons) or None,
        website_url=options.website_url,
        on_duplicate="error",
        auth=configuration.auth,
        mask_error_details=options.mask_error_details,
        request_state_security=options.request_state_security,
        session_state_store=options.session_state_store,
        cache_ttl=options.cache_ttl_seconds,
        cache_scope=options.cache_scope,
    )
    for extension in options.extensions:
        try:
            clone = extension.clone()
            server.add_extension(clone)
        except Exception as error:
            raise FeatureConfigurationError(
                f"Could not configure MCP extension {type(extension).__name__}"
            ) from error
    server.add_middleware(_OperationScope(container, app))
    server.add_middleware(ComponentValidation(server))
    for middleware in (*options.middleware, *configuration.middleware):
        server.add_middleware(middleware)
    return server


def install_mcp(
    app: FastAPI,
    sources: Sequence[OperationSource],
    options: McpOptions,
    *,
    path: str,
    container: AsyncContainer | None,
    server: FastMCP,
    discovery: Sequence[Route],
) -> Lifespan[FastAPI]:
    for source in sources:
        server.mount(source.server, namespace=source.namespace)
    mcp_app = server.http_app(
        path=MOUNTED_ENDPOINT_PATH, stateless_http=options.stateless_http
    )
    app.router.routes.extend(discovery)
    app.mount(path, mcp_app)
    if container is None:
        return mcp_app.lifespan
    return _with_application_container(mcp_app.lifespan, container)


def validate_mounts(mounts: Sequence[MountOptions], *, masked: bool) -> None:
    namespaces: set[str] = set()
    servers: set[int] = set()
    for mount in mounts:
        if mount.server.auth is not None:
            raise FeatureConfigurationError(
                "Configure MCP HTTP authentication on Mcp(auth=...), not on a "
                "mounted server"
            )
        if masked and not mount.server._mask_error_details:
            raise FeatureConfigurationError(
                f"Mcp(mask_error_details=True) cannot mask mounted server "
                f"{mount.server.name!r}; create it with mask_error_details=True"
            )
        if mount.namespace in namespaces or id(mount.server) in servers:
            raise FeatureConfigurationError(
                "Mount each MCP server once, with its own McpMount(namespace=)"
            )
        namespaces.add(mount.namespace)
        servers.add(id(mount.server))


def validate_routes(
    app: FastAPI,
    routers: tuple[APIRouter, ...],
    path: str,
    *,
    discovery: Sequence[Route],
) -> tuple[Route, ...]:
    methods: tuple[str, ...] = ("GET", "POST", "DELETE")
    endpoints = [
        (path, methods),
        (path + "/", methods),
        *((item.path, tuple(sorted(item.methods or {"GET"}))) for item in discovery),
    ]
    omit_alias = False
    has_oauth_metadata = any(
        item.path.startswith("/.well-known/oauth-authorization-server")
        for item in discovery
    )
    for router in (app.router, *routers):
        for route in router.routes:
            for endpoint, verbs in endpoints:
                for method in verbs:
                    scope: Scope = {
                        "type": "http",
                        "path": endpoint,
                        "root_path": "",
                        "method": method,
                    }
                    match, _ = route.matches(scope)
                    if match is Match.FULL or (
                        endpoint == path and match is Match.PARTIAL
                    ):
                        if (
                            endpoint == "/.well-known/openid-configuration"
                            and endpoint != path
                            and has_oauth_metadata
                        ):
                            omit_alias = True
                            continue
                        raise FeatureConfigurationError(
                            f"MCP path {path!r} conflicts with an existing route "
                            f"matching {method} {endpoint}"
                        )
    return tuple(
        route
        for route in discovery
        if not omit_alias or route.path != "/.well-known/openid-configuration"
    )


def _with_application_container(
    lifespan: Any, container: AsyncContainer
) -> Lifespan[FastAPI]:
    @asynccontextmanager
    async def bound(app: FastAPI) -> AsyncGenerator[Any, None]:
        with application_container(container):
            async with lifespan(app) as state:
                yield state

    return bound


class _OperationScope(Middleware):
    def __init__(self, container: AsyncContainer | None, app: FastAPI) -> None:
        self._container = container
        self._app = app

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope():
            return await call_next(context)

    async def on_read_resource(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope():
            return await call_next(context)

    async def on_get_prompt(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope():
            return await call_next(context)

    def _scope(self) -> AbstractAsyncContextManager[None]:
        try:
            request: Request | None = get_http_request()
        except RuntimeError:
            request = None
        return operation_scope(self._container, request, app=self._app)
