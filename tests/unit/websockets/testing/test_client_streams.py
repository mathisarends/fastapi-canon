import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI

from fastapi_canon import Composition, Error, Feature, Inject, Router, WebSocket, public
from fastapi_canon.testing import WebSocketTestClient
from fastapi_canon.websockets import Connection, ConnectionClose
from fastapi_canon.websockets.testing import CallFailed, SocketClosed, StreamCompleted


class Missing(Exception):
    pass


MISSING = Error(error=Missing, status=404, code="missing")


@pytest.fixture
def stopped() -> list[int]:
    return []


@pytest.fixture
def app(stopped: list[int]) -> FastAPI:
    feed = Router(requires=public, namespace="feed")

    @feed.ws.stream()
    async def numbers(first: int) -> AsyncIterator[int]:
        try:
            yield first
            yield first + 1
            await asyncio.Event().wait()
        finally:
            stopped.append(first)

    @feed.ws.stream()
    async def letters() -> AsyncIterator[str]:
        yield "a"
        yield "b"

    @feed.ws.stream(raises=[MISSING])
    async def broken() -> AsyncIterator[int]:
        yield 1
        raise Missing

    @feed.ws.method()
    async def leave(connection: Inject[Connection]) -> None:
        await connection.close(ConnectionClose.NORMAL, reason="left")

    feature = Feature(name="feed", routers=[feed])
    return Composition(websocket=WebSocket(requires=public), features=[feature]).build(
        FastAPI()
    )


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[WebSocketTestClient]:
    async with asyncio.timeout(5), WebSocketTestClient(app, "/ws") as connected:
        yield connected


async def test_concurrent_streams_receive_only_their_own_messages(
    client: WebSocketTestClient, stopped: list[int]
) -> None:
    async with client.stream("feed.numbers", {"first": 1}) as low:
        async with client.stream("feed.numbers", {"first": 10}) as high:
            assert await high.next(timeout_seconds=5) == 10
            assert await low.next() == 1
            assert await high.next() == 11
        assert stopped == [10]
        assert await low.next() == 2
    assert stopped == [10, 1]


async def test_a_completed_stream_ends_iteration_and_names_itself(
    client: WebSocketTestClient,
) -> None:
    async with client.stream("feed.letters") as letters:
        assert [letter async for letter in letters] == ["a", "b"]
        with pytest.raises(StreamCompleted, match=r"feed\.letters"):
            await letters.next()


async def test_a_declared_stream_error_raises_its_problem(
    client: WebSocketTestClient,
) -> None:
    async with client.stream("feed.broken") as broken:
        assert await broken.next() == 1
        with pytest.raises(CallFailed) as failure:
            await broken.next()
    assert failure.value.code == "missing"
    assert failure.value.problem is not None
    assert failure.value.problem.title == "Missing"


async def test_a_refused_stream_raises_like_a_request(
    client: WebSocketTestClient,
) -> None:
    with pytest.raises(CallFailed) as failure:
        async with client.stream("feed.numbers", {"first": "one"}):
            pytest.fail("The stream must not open")
    assert failure.value.numeric_code == -32602


async def test_waiting_for_a_message_times_out(client: WebSocketTestClient) -> None:
    async with client.stream("feed.numbers", {"first": 1}) as numbers:
        assert [await numbers.next(), await numbers.next()] == [1, 2]
        with pytest.raises(TimeoutError):
            await numbers.next(timeout_seconds=0.01)


async def test_a_closed_connection_ends_the_stream(
    client: WebSocketTestClient,
) -> None:
    async with client.stream("feed.numbers", {"first": 1}) as numbers:
        with pytest.raises(SocketClosed):
            await client.request("feed.leave")
        assert await numbers.next() == 1
        assert await numbers.next() == 2
        with pytest.raises(SocketClosed):
            await numbers.next()


async def test_notifications_of_other_streams_stay_on_the_client(
    client: WebSocketTestClient,
) -> None:
    async with client.stream("feed.numbers", {"first": 1}) as numbers:
        opened = await client.request("feed.letters.open")
        method, message = await client.next_notification(timeout_seconds=5)
        assert (method, message) == ("feed.letters", {**opened, "payload": "a"})
        assert await numbers.next() == 1
