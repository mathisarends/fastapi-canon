from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import (
    Column,
    Float,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    cast,
    delete,
    extract,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import ColumnElement

from fastapi_canon.routing import Inject


class Outbox[T]:
    def __init__(
        self,
        name: str,
        event_type: type[T],
        *,
        metadata: MetaData | None = None,
        lease_seconds: float = 60,
        retry_seconds: float = 5,
    ) -> None:
        for seconds in (lease_seconds, retry_seconds):
            if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
                raise ValueError("Outbox durations must be finite and positive")
        self._event_type = event_type
        self._codec: TypeAdapter[T] = TypeAdapter(event_type)
        self._lease_seconds = lease_seconds
        self._retry_seconds = retry_seconds
        self.table = Table(
            name,
            metadata if metadata is not None else MetaData(),
            Column("id", Integer, primary_key=True),
            Column("payload", Text, nullable=False),
            Column("available_at", Float, nullable=False, index=True),
            Column("lease_token", Uuid),
        )

    async def __call__(
        self,
        *,
        sessions: Inject[async_sessionmaker[AsyncSession]],
    ) -> AsyncGenerator[T | None]:
        claim = await self._claim(sessions)
        if claim is None:
            yield None
            return
        owned = (self.table.c.id == claim.id) & (
            self.table.c.lease_token == claim.token
        )
        try:
            event = self._codec.validate_json(claim.payload)
            async with asyncio.TaskGroup() as group:
                heartbeat = group.create_task(self._renew(sessions, owned))
                try:
                    yield event
                finally:
                    heartbeat.cancel()
        except Exception:
            async with sessions.begin() as session:
                await session.execute(
                    update(self.table)
                    .where(owned)
                    .values(
                        lease_token=None,
                        available_at=_now(session) + self._retry_seconds,
                    )
                )
            raise
        async with sessions.begin() as session:
            await session.execute(delete(self.table).where(owned))

    async def enqueue(self, session: AsyncSession, event: T) -> None:
        if not isinstance(event, self._event_type):
            raise TypeError(f"Expected {self._event_type.__name__}")
        await session.execute(
            insert(self.table).values(
                payload=self._codec.dump_json(event).decode(),
                available_at=_now(session),
            )
        )

    async def _claim(self, sessions: async_sessionmaker[AsyncSession]) -> _Claim | None:
        token = uuid4()
        async with sessions.begin() as session:
            now = _now(session)
            columns = self.table.c
            ready = columns.available_at <= now
            candidate = (
                select(columns.id)
                .where(ready)
                .order_by(columns.available_at, columns.id)
                .limit(1)
                .with_for_update(skip_locked=True)
                .scalar_subquery()
            )
            result = await session.execute(
                update(self.table)
                .where(columns.id == candidate, ready)
                .values(lease_token=token, available_at=now + self._lease_seconds)
                .returning(columns.id, columns.payload)
            )
            row = result.one_or_none()
            if row is None:
                return None
            return _Claim(row.id, token, row.payload)

    async def _renew(
        self, sessions: async_sessionmaker[AsyncSession], owned: ColumnElement[bool]
    ) -> None:
        while True:
            await asyncio.sleep(self._lease_seconds / 3)
            async with sessions.begin() as session:
                renewed = await session.scalar(
                    update(self.table)
                    .where(owned)
                    .values(available_at=_now(session) + self._lease_seconds)
                    .returning(self.table.c.id)
                )
                if renewed is None:
                    raise RuntimeError(f"Lost lease on {self.table.name}")


@dataclass(frozen=True, slots=True)
class _Claim:
    id: int
    token: UUID
    payload: str


def _now(session: AsyncSession) -> ColumnElement[float]:
    if session.get_bind().dialect.name == "sqlite":
        return (func.julianday("now", type_=Float()) - 2440587.5) * 86400
    return cast(extract("epoch", func.statement_timestamp()), Float)
