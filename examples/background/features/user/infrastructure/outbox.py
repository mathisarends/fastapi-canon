from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import Column, MetaData, Table, Uuid, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from examples.background.features.user.application.ports import (
    PublishUserEvent,
    UserEvents,
)
from examples.background.features.user.domain.events import UserCreated

pending = Table(
    "pending_welcome", MetaData(), Column("user_id", Uuid, primary_key=True)
)


class RecordUserEvent(PublishUserEvent):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __call__(self, event: UserCreated) -> None:
        await self._session.execute(insert(pending).values(user_id=event.user_id))


class PendingUsers(UserEvents):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def claim(self) -> AsyncGenerator[UserCreated | None]:
        async with self._sessions() as session:
            user_id = await session.scalar(select(pending.c.user_id).limit(1))
        if user_id is None:
            yield None
            return
        yield UserCreated(user_id)
        async with self._sessions.begin() as session:
            await session.execute(delete(pending).where(pending.c.user_id == user_id))
