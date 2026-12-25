from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from itertools import count, cycle
from typing import Any

import httpx2
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills import SkillsClientExtension
from fastmcp.utilities.asgi_transport import StreamingASGITransport
from starlette.types import Receive, Send
from starlette.types import Scope as AsgiScope

from fastapi_canon import Composition, Feature, Router
from fastapi_canon.integrations.mcp import Mcp, McpMount


class Service:
    def __init__(self, identifier: str) -> None:
        self.identifier = identifier


class Services(Provider):
    def __init__(self, events: list[str], *, identifier_prefix: str = "") -> None:
        super().__init__()
        self.events = events
        self._identifier_prefix = identifier_prefix
        self._identifiers = count()

    @provide(scope=Scope.REQUEST)
    async def service(self) -> AsyncGenerator[Service, BaseException | None]:
        self.events.append("open")
        try:
            identifier = f"{self._identifier_prefix}{next(self._identifiers)}"
            exception = yield Service(identifier)
            if exception is not None:
                self.events.append("rollback")
            else:
                self.events.append("commit")
        except BaseException:
            self.events.append("rollback")
            raise
        finally:
            self.events.append("close")


def application(
    source: Router | FastMCP, events: list[str], path: str = "/mcp", **settings: Any
) -> FastAPI:
    routers = [source] if isinstance(source, Router) else []
    mounts = [
        McpMount(server=server, namespace="portfolio")
        for server in [source]
        if isinstance(server, FastMCP)
    ]
    feature = Feature(
        name="portfolio",
        routers=routers,
        providers=[lambda: Services(events, identifier_prefix=f"{path}:")],
        mcp_mounts=mounts,
    )
    options = Mcp(path=path, **settings)
    return Composition(features=[feature], mcp=options).build(FastAPI(title="Maximus"))


@asynccontextmanager
async def connected(
    app: FastAPI,
    path: str = "/mcp",
    *,
    auth: str | None = None,
    skills: bool = False,
    answers: dict[str, Any] | None = None,
    peer: FastAPI | None = None,
) -> AsyncIterator[Client[Any]]:
    replicas = _ToolCallsRotate(app, peer or app)

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        **kwargs: Any,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=StreamingASGITransport(replicas),
            headers=headers,
            timeout=timeout,
            auth=auth,
            **kwargs,
        )

    async def answer(*_: Any) -> dict[str, Any] | None:
        return answers

    transport = StreamableHttpTransport(
        "http://testserver" + path, httpx_client_factory=factory
    )
    async with (
        app.router.lifespan_context(app),
        Client(
            transport,
            timeout=5,
            auth=auth,
            extensions=[SkillsClientExtension()] if skills else (),
            elicitation_handler=answer if answers is not None else None,
        ) as client,
    ):
        yield client


class _ToolCallsRotate:
    def __init__(self, app: FastAPI, peer: FastAPI) -> None:
        self._first = app
        self._replicas = cycle([app, peer])

    async def __call__(self, scope: AsgiScope, receive: Receive, send: Send) -> None:
        replica = self._first
        served = scope["path"].endswith("/")
        if served and (b"mcp-method", b"tools/call") in scope["headers"]:
            replica = next(self._replicas)
        await replica(scope, receive, send)
