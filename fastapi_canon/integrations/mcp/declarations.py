from __future__ import annotations

from dataclasses import dataclass
from itertools import chain
from typing import ClassVar

from fastapi_canon.diagnostics import McpEndpointInfo
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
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
            from .checks import (
                check_authentication,
                check_dependencies,
                check_errors,
                check_names,
            )
            from .configuration import prepare_runtime
            from .operations import declared_mounts, router_mounts
            from .runtime import (
                install_mcp,
                prepare_mcp_server,
                validate_mounts,
                validate_routes,
            )
        except ModuleNotFoundError as error:
            if error.name != "fastmcp":
                raise
            raise FeatureConfigurationError(
                "Install fastapi-canon[mcp] to enable MCP"
            ) from error
        mounts: tuple[McpMount, ...] = tuple(part for _, part in context.parts)
        validate_mounts(mounts, masked=self.mask_error_details is True)
        if context.app.middleware_stack is not None:
            raise FeatureConfigurationError("install MCP before the app starts")
        root = context.root_router
        path = self.path if root is None else root.prefix + self.path
        try:
            validate_routes(context.app, context.routers, path)
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E001",
                str(error),
                "Move the conflicting HTTP route or choose a different MCP path.",
            ) from error
        try:
            runtime = prepare_runtime(self, context.container)
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E002",
                str(error),
                "Use synchronous factories that borrow the APP container without "
                "starting resources.",
            ) from error
        name = self.name if self.name is not None else context.app.title
        try:
            server = prepare_mcp_server(
                name,
                self,
                app=context.app,
                container=context.container,
                configuration=runtime,
            )
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.mcp.E003",
                str(error),
                "Use extensions with distinct identifiers that can produce an unbound clone.",
            ) from error
        mounted = declared_mounts(context)
        routed = router_mounts(context, self)
        declared = (*mounted, *routed)
        check_names(context, declared)
        check_dependencies(context, declared)
        check_errors(context, declared)
        authenticated = runtime.auth is not None
        if mounted and not authenticated:
            check_authentication(context, path)
        return Installer(
            lambda app, container: install_mcp(
                app, declared, self, path=path, container=container, server=server
            ),
            mcp_endpoints=(McpEndpointInfo(path, authenticated),),
            mcp_operations=tuple(
                chain.from_iterable(mount.operations for mount in routed)
            ),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class McpMount(MountOptions):
    integration: ClassVar[type[Integration]] = Mcp
