import asyncio
import json
from contextlib import asynccontextmanager

from fastapi_canon import Router
from fastapi_canon.websockets import Limits, Middleware
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.testing import InMemorySocketFactory

from tests.fixtures.websocket_calls import group_of
from tests.fixtures.websockets import app_for


async def test_ping_bypasses_saturated_handlers_and_observation():
    async with asyncio.timeout(10):
        entered = asyncio.Event()
        release = asyncio.Event()
        middleware_calls = []

        class RequestRecorder(Middleware):
            @asynccontextmanager
            async def request(self, scope):
                middleware_calls.append(scope)
                yield

        router = Router(namespace="test")

        @router.ws.method()
        async def work() -> None:
            entered.set()
            await release.wait()

        service = ServiceDefinition(
            limits=Limits(max_concurrency=1, max_pending_requests=1),
            middleware=[RequestRecorder()],
        )
        service.socket("/ws", groups=[group_of(router)])
        async with InMemorySocketFactory(app_for(service)) as factory:
            client = await factory("ws://test/ws")
            await client.send(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "test.work"})
            )
            await entered.wait()
            for request in (
                {"jsonrpc": "2.0", "id": 2, "method": "$/ping", "params": {}},
                [{"jsonrpc": "2.0", "id": "ping", "method": "$/ping"}],
            ):
                await client.send(json.dumps(request))
                response = json.loads(await client.recv())
                item = response[0] if isinstance(response, list) else response
                assert item["result"] is None
            assert len(middleware_calls) == 1
            await client.send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "$/ping",
                        "params": {"bad": True},
                    }
                )
            )
            assert json.loads(await client.recv())["error"]["code"] == -32600
            assert len(middleware_calls) == 1
            release.set()
            assert json.loads(await client.recv())["id"] == 1
