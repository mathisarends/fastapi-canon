import asyncio
from dataclasses import dataclass

import httpx2
import pytest
from dishka import AsyncContainer, Provider, Scope
from fastapi import FastAPI
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.utilities.asgi_transport import StreamingASGITransport
from pydantic import ConfigDict, Field

from fastapi_canon import Application, Feature, Router, gate
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import (
    Instrumentation,
    SdkProviders,
    Telemetry,
)
from tests.fixtures.mcp import connected
from tests.fixtures.telemetry import SpanCapture


@dataclass(frozen=True)
class ToolCapability:
    turn: str
    tools: tuple[str, ...]


class ToolAccessRegistry:
    def __init__(self) -> None:
        self.capabilities: dict[str, ToolCapability] = {}
        self.executions: list[tuple[str, str]] = []

    async def issue(self, token: str, capability: ToolCapability) -> None:
        self.capabilities[token] = capability

    async def verify(self, token: str) -> ToolCapability | None:
        return self.capabilities.get(token)

    async def execute(self, token: str, turn: str, tool: str) -> str:
        capability = await self.verify(token)
        if (
            capability is None
            or capability.turn != turn
            or tool not in capability.tools
        ):
            raise PermissionError("capability does not authorize this turn and tool")
        self.executions.append((turn, tool))
        return turn + ":" + tool

    async def revoke(self, token: str) -> None:
        del self.capabilities[token]


class ToolCapabilityToken(AccessToken):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    registry: ToolAccessRegistry = Field(exclude=True)


class ToolCapabilityVerifier(TokenVerifier):
    def __init__(self, container: AsyncContainer) -> None:
        super().__init__()
        self.container = container

    async def verify_token(self, token: str) -> AccessToken | None:
        registry = await self.container.get(ToolAccessRegistry)
        capability = await registry.verify(token)
        if capability is None:
            return None
        return ToolCapabilityToken(
            token=token,
            client_id=capability.turn,
            scopes=list(capability.tools),
            registry=registry,
        )


@pytest.mark.parametrize(
    ("telemetry_enabled", "port_span_names"),
    [
        pytest.param(False, set(), id="off"),
        pytest.param(
            True,
            {"ToolAccessRegistry.verify", "ToolAccessRegistry.execute"},
            id="on",
        ),
    ],
)
async def test_typed_capability_authentication_over_instrumented_http(
    telemetry_enabled: bool,
    port_span_names: set[str],
) -> None:
    registry = ToolAccessRegistry()
    await registry.issue("turn-capability", ToolCapability("turn-1", ("read",)))
    dependencies = Provider()
    dependencies.provide(lambda: registry, provides=ToolAccessRegistry, scope=Scope.APP)
    router = Router(namespace="tools")

    @gate()
    async def can_read() -> bool:
        token = get_access_token()
        return token is not None and "read" in token.scopes

    @gate()
    async def can_write() -> bool:
        token = get_access_token()
        return token is not None and "write" in token.scopes

    @router.mcp.tool(requires=can_read)
    async def read(turn: str) -> str:
        token = get_access_token()
        assert isinstance(token, ToolCapabilityToken)
        assert "registry" not in token.model_dump()
        return await token.registry.execute(token.token, turn, "read")

    writes: list[str] = []

    @router.mcp.tool(requires=can_write)
    async def write() -> str:
        writes.append("write")
        return "written"

    feature = Feature(
        name="tools",
        routers=[router],
        providers=[dependencies],
        integrations=[Instrumentation(port=ToolAccessRegistry)],
    )
    with SpanCapture() as capture:
        app = Application(
            features=[feature],
            integrations=[
                Telemetry(sdk=SdkProviders(tracer_provider=capture.provider))
                if telemetry_enabled
                else Telemetry.disabled(),
                Mcp(auth_factory=ToolCapabilityVerifier),
            ],
        ).build(FastAPI())

        async with (
            asyncio.timeout(10),
            connected(app, auth="turn-capability") as client,
            httpx2.AsyncClient(
                transport=StreamingASGITransport(app), base_url="http://testserver"
            ) as http,
        ):
            assert {tool.name for tool in await client.list_tools()} == {
                "tools_read",
                "tools_write",
            }
            assert (
                await client.call_tool("tools_read", {"turn": "turn-1"})
            ).data == "turn-1:read"
            wrong_turn = await client.call_tool(
                "tools_read", {"turn": "turn-2"}, raise_on_error=False
            )
            assert wrong_turn.is_error
            denied = await client.call_tool("tools_write", raise_on_error=False)
            assert denied.is_error
            assert writes == []
            invalid = await http.post(
                "/mcp/",
                headers={"Authorization": "Bearer invalid"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            assert invalid.status_code == 401
            await registry.revoke("turn-capability")
            revoked = await http.post(
                "/mcp/",
                headers={"Authorization": "Bearer turn-capability"},
                json={"jsonrpc": "2.0", "id": 2, "method": "initialize"},
            )
            assert revoked.status_code == 401

        assert registry.executions == [("turn-1", "read")]
        assert {
            span.name
            for span in capture.spans
            if span.name.startswith("ToolAccessRegistry.")
        } == port_span_names
