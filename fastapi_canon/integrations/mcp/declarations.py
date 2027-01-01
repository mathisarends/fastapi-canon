from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import ClassVar

from fastapi_canon.diagnostics import McpEndpointInfo, McpMountInfo
from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError
from fastapi_canon.integrations.base import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationError,
)

from .options import McpOptions, MountOptions


@dataclass(frozen=True, slots=True, kw_only=True)
class Mcp(McpOptions):
    def prepare(self, context: IntegrationContext) -> Installer:
        try:
            from .checks import (  # noqa: PLC0415 -- load the optional dependency only when used
                check_authentication,
                check_dependencies,
                check_errors,
                check_names,
            )
            from .configuration import prepare_runtime  # noqa: PLC0415 -- load the optional dependency only when used
            from .operations import mounted_sources, router_sources  # noqa: PLC0415 -- load the optional dependency only when used
            from .runtime import (  # noqa: PLC0415 -- load the optional dependency only when used
                install_mcp,
                prepare_endpoint,
                validate_mounts,
                validate_routes,
            )
        except ModuleNotFoundError as error:
            if error.name != "fastmcp":
                raise
            raise MissingDependencyError(
                "Install fastapi-canon[mcp] to enable MCP"
            ) from error
        mounts: tuple[McpMount, ...] = tuple(part for _, part in context.parts)
        validate_mounts(mounts, masked=self.mask_error_details is True)
        if context.app.middleware_stack is not None:
            raise FeatureConfigurationError("install MCP before the app starts")
        root = context.root_router
        path = self.path if root is None else root.prefix + self.path
        try:
            runtime = prepare_runtime(
                self,
                context.container,
                mount_path=context.app.root_path.rstrip("/") + path,
            )
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E002",
                str(error),
                "Check the auth provider and use synchronous factories that "
                "borrow the APP container without starting resources.",
            ) from error
        try:
            discovery = validate_routes(
                context.app, context.routers, path, discovery=runtime.discovery
            )
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E001",
                str(error),
                (
                    "Reserve the reported HTTP method and path for MCP or its "
                    "provider metadata."
                ),
            ) from error
        routed = router_sources(context, self)
        name = self.name if self.name is not None else context.app.title
        try:
            server = prepare_endpoint(
                name,
                self,
                app=context.app,
                container=context.container,
                configuration=runtime,
                routed=routed,
            )
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E003",
                str(error),
                (
                    "Use extensions with distinct identifiers that can produce an "
                    "unbound clone."
                ),
            ) from error
        mounted = mounted_sources(context)
        sources = (*mounted, *routed)
        check_names(context, sources)
        check_dependencies(context, sources)
        check_errors(context, sources)
        authenticated = runtime.auth is not None
        descriptions = tuple(
            McpMountInfo(
                source.feature,
                source.namespace or "",
                source.gate.names if source.gate else (),
                source.public,
            )
            for source in mounted
        )
        if mounted and not authenticated:
            check_authentication(context, path)
        return Installer(
            lambda app, container: install_mcp(
                app,
                sources,
                self,
                path=path,
                container=container,
                server=server,
                discovery=discovery,
            ),
            mcp_endpoints=(McpEndpointInfo(path, authenticated, descriptions),),
            mcp_operations=tuple(
                chain.from_iterable(source.operations for source in routed)
            ),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class McpMount(MountOptions):
    integration: ClassVar[type[Integration]] = Mcp
