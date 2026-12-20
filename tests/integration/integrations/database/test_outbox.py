import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
from dishka import Scope
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from sqlalchemy import Table, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import registry

from fastapi_canon import APIRouter, Composition, Feature, Inject, Workers
from fastapi_canon.integrations.database import Database, Outbox, Tables


class TurnRequested(BaseModel):
    turn_id: str


@pytest.fixture
async def turns(database: Database) -> Outbox[TurnRequested]:
    outbox = Outbox("turn_requests", TurnRequested, retry_seconds=0.01)
    async with (
        asyncio.timeout(10),
        database.open_engine() as engine,
        engine.begin() as connection,
    ):
        await connection.run_sync(outbox.table.create)
    return outbox


async def test_http_transaction_and_later_worker_recovery(
    database: Database, items: Table, turns: Outbox[TurnRequested]
) -> None:
    http = APIRouter()
    workers = Workers()
    deliveries: list[TurnRequested] = []

    class Item:
        name: str

    mappings = registry()
    mappings.map_imperatively(Item, items)

    @http.post("/turns/{turn_id}", status_code=202)
    async def start(turn_id: str, session: Inject[AsyncSession]) -> str:
        await session.execute(insert(items).values(name=turn_id))
        await turns.enqueue(session, TurnRequested(turn_id=turn_id))
        if turn_id == "rejected":
            raise HTTPException(409)
        return turn_id

    @workers.consume(turns, poll_seconds=0.01)
    async def process(event: TurnRequested, session: Inject[AsyncSession]) -> None:
        deliveries.append(event)
        if len(deliveries) == 2:
            duplicate = Item()
            duplicate.name = event.turn_id
            session.add(duplicate)
            return
        await session.execute(insert(items).values(name=f"done-{event.turn_id}"))
        if len(deliveries) == 1:
            raise RuntimeError("interrupted turn")

    feature = Feature(
        name="turns",
        routers=[http],
        integrations=[Tables(items, turns.table)],
        workers=[workers],
    )
    composition = Composition(features=[feature], integrations=[database])
    app = composition.build(FastAPI())
    async with (
        asyncio.timeout(10),
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        rejected = await client.post("/turns/rejected")
        accepted = await client.post("/turns/one")
        assert (rejected.status_code, accepted.status_code) == (409, 202)
        assert deliveries == []

    async with asyncio.timeout(10), composition.container() as container:
        sessions = await container.get(async_sessionmaker[AsyncSession])
        async with sessions() as session:
            result = await session.scalars(select(items.c.name))
            assert result.all() == ["one"]
            payloads = await session.scalars(select(turns.table.c.payload))
            assert payloads.all() == [TurnRequested(turn_id="one").model_dump_json()]
        async with asyncio.TaskGroup() as group:
            worker = group.create_task(workers.run(container))
            while True:
                async with sessions() as session:
                    if await session.scalar(select(turns.table.c.id)) is None:
                        break
                await asyncio.sleep(0)
            worker.cancel()
        async with sessions() as session:
            result = await session.scalars(select(items.c.name).order_by(items.c.name))
            assert result.all() == ["done-one", "one"]
    assert deliveries == [TurnRequested(turn_id="one")] * 3


async def test_expired_delivery_cannot_acknowledge_new_owner(
    database: Database, turns: Outbox[TurnRequested]
) -> None:
    composition = Composition(integrations=[database])
    entered = asyncio.Event()
    release = asyncio.Event()
    received: list[str] = []

    async def process(event: TurnRequested) -> None:
        received.append(event.turn_id)
        entered.set()
        await release.wait()

    async with asyncio.timeout(10), composition.container() as container:
        async with container(scope=Scope.REQUEST) as scoped:
            session = await scoped.get(AsyncSession)
            await turns.enqueue(session, TurnRequested(turn_id="one"))
        sessions = await container.get(async_sessionmaker[AsyncSession])
        async with asyncio.TaskGroup() as group:
            first = group.create_task(_deliver(turns, process, sessions))
            await entered.wait()
            assert not await _deliver(turns, process, sessions)
            async with sessions.begin() as session:
                await session.execute(update(turns.table).values(available_at=0))
            entered.clear()
            second = group.create_task(_deliver(turns, process, sessions))
            await entered.wait()
            second.cancel()
            release.set()
        assert first.result() and second.cancelled()
        async with sessions.begin() as session:
            assert await session.scalar(select(turns.table.c.lease_token)) is not None
            await session.execute(update(turns.table).values(available_at=0))
        assert await _deliver(turns, process, sessions)
        assert not await _deliver(turns, process, sessions)
    assert received == ["one", "one", "one"]


async def test_long_turn_renews_lease_without_holding_claim_transaction(
    database: Database,
) -> None:
    queue = Outbox("long_turns", TurnRequested, lease_seconds=1)
    composition = Composition(integrations=[database])
    entered = asyncio.Event()
    release = asyncio.Event()

    async def process(event: TurnRequested) -> None:
        entered.set()
        await release.wait()

    async with asyncio.timeout(10), composition.container() as container:
        sessions = await container.get(async_sessionmaker[AsyncSession])
        async with sessions.begin() as session:
            connection = await session.connection()
            await connection.run_sync(queue.table.create)
            await queue.enqueue(session, TurnRequested(turn_id="long"))
        async with asyncio.TaskGroup() as group:
            group.create_task(_deliver(queue, process, sessions))
            await entered.wait()
            deadline = select(queue.table.c.available_at)
            async with sessions() as session:
                before = await session.scalar(deadline)
            while True:
                async with sessions() as session:
                    after = await session.scalar(deadline)
                if after != before:
                    break
                await asyncio.sleep(0)
            assert before is not None and after is not None and after > before
            assert not await _deliver(queue, process, sessions)
            release.set()


async def test_competing_consumers_claim_each_command_once(
    database: Database, turns: Outbox[TurnRequested]
) -> None:
    composition = Composition(integrations=[database])
    received: list[str] = []
    both_busy = asyncio.Event()

    async def process(event: TurnRequested) -> None:
        received.append(event.turn_id)
        if len(received) == 2:
            both_busy.set()
        await both_busy.wait()

    async with asyncio.timeout(10), composition.container() as container:
        sessions = await container.get(async_sessionmaker[AsyncSession])
        async with sessions.begin() as session:
            for name in ("first", "second"):
                await turns.enqueue(session, TurnRequested(turn_id=name))
        async with asyncio.TaskGroup() as group:
            for _ in range(3):
                group.create_task(_deliver(turns, process, sessions))
        assert sorted(received) == ["first", "second"]
        assert not await _deliver(turns, process, sessions)


async def _deliver(
    queue: Outbox[TurnRequested],
    process: Callable[[TurnRequested], Awaitable[None]],
    sessions: async_sessionmaker[AsyncSession],
) -> bool:
    async with asynccontextmanager(queue)(sessions=sessions) as event:
        if event is None:
            return False
        await process(event)
        return True
