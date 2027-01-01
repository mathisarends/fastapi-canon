from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI, Request
from fastmcp import FastMCP
from fastmcp.resources.template import match_uri_template
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.telemetry import suppress_fastmcp_telemetry
from starlette.routing import Match
from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import McpTracing

from .component_validation import ComponentValidation
from .components import GuardedMount
from .configuration import MOUNTED_ENDPOINT_PATH
from .dependencies import application_container, operation_scope
from .records import record_operation

if TYPE_CHECKING:
    from starlette.routing import Route

    from fastapi_canon.diagnostics import McpKind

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
    routed: Sequence[OperationSource],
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
    server.add_middleware(_OperationScope(container, app, routed))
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
        child = source.server
        if source.gate is not None:
            child = GuardedMount(child, source.gate)
        server.mount(child, namespace=source.namespace)
    mcp_app = server.http_app(
        path=MOUNTED_ENDPOINT_PATH, stateless_http=options.stateless_http
    )
    if McpTracing.available(container):
        mcp_app.add_middleware(_OperationSpans)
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


def _operation_names(
    routed: Sequence[OperationSource],
) -> tuple[set[tuple[McpKind, str]], tuple[str, ...]]:
    names: set[tuple[McpKind, str]] = set()
    templates: list[str] = []
    for source in routed:
        for operation in source.operations:
            names.add((operation.kind, operation.name))
            if operation.kind == "resource" and "{" in operation.name:
                templates.append(operation.name)
    return names, tuple(templates)


class _OperationSpans:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with suppress_fastmcp_telemetry():
            await self.app(scope, receive, send)


class _OperationScope(Middleware):
    def __init__(
        self,
        container: AsyncContainer | None,
        app: FastAPI,
        routed: Sequence[OperationSource],
    ) -> None:
        self._container = container
        self._app = app
        names, templates = _operation_names(routed)
        self._names = names
        self._templates = templates

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope("tool", context.message.name):
            return await call_next(context)

    async def on_read_resource(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope(
            "resource",
            str(context.message.uri),
            templates=self._templates,
        ):
            return await call_next(context)

    async def on_get_prompt(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        async with self._scope("prompt", context.message.name):
            return await call_next(context)

    @asynccontextmanager
    async def _scope(
        self, kind: McpKind, name: str, *, templates: Sequence[str] = ()
    ) -> AsyncGenerator[None]:
        try:
            request: Request | None = get_http_request()
        except RuntimeError:
            request = None
        request_id = (
            request.scope.get("_canon_request_id") if request is not None else None
        )
        operation = name if (kind, name) in self._names else None
        tracing = await McpTracing.resolve(self._container)
        parent = (
            request.scope.get("_canon_server_span") if request is not None else None
        )
        finish = None
        if tracing is not None:
            label = operation
            if label is None and templates:
                label = next(
                    (
                        uri
                        for uri in templates
                        if match_uri_template(name, uri) is not None
                    ),
                    None,
                )
            finish = tracing.start(f"mcp.{kind}", label, parent)
        with record_operation(request_id, kind, operation, end_span=finish):
            async with operation_scope(self._container, request, app=self._app):
                yield
