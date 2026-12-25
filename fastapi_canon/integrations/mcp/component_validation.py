from collections.abc import Sequence
from typing import Any

from fastmcp import FastMCP
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.utilities.components import FastMCPComponent

from fastapi_canon.errors import FeatureConfigurationError


class ComponentValidation(Middleware):
    def __init__(self, server: FastMCP) -> None:
        self._server = server

    async def on_list_tools(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        result = await call_next(context)
        _validate_components(result)
        return result

    on_list_prompts = on_list_tools
    on_list_resources = on_list_tools
    on_list_resource_templates = on_list_tools

    async def on_call_tool(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        tools = await self._server.list_tools()
        _validate_components(tools)
        return await call_next(context)

    async def on_get_prompt(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        prompts = await self._server.list_prompts()
        _validate_components(prompts)
        return await call_next(context)

    async def on_read_resource(
        self, context: MiddlewareContext[Any], call_next: Any
    ) -> Any:
        resources = await self._server.list_resources()
        _validate_components(resources)
        templates = await self._server.list_resource_templates()
        _validate_components(templates)
        return await call_next(context)


def _validate_components(components: Sequence[FastMCPComponent]) -> None:
    seen: set[str] = set()
    for component in components:
        if component.key in seen:
            raise FeatureConfigurationError(
                f"Duplicate MCP component {component.key!r}; "
                "set a distinct operation name, Router(namespace=) or "
                "McpMount(namespace=)"
            )
        seen.add(component.key)
