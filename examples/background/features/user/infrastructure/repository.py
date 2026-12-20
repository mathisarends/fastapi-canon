from uuid import UUID

from sqlalchemy import Column, MetaData, String, Table, Uuid, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from examples.background.features.user.application.ports import Users

users = Table(
    "users",
    MetaData(),
    Column("id", Uuid, primary_key=True),
    Column("email", String, nullable=False, unique=True),
)


class SqlUsers(Users):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, user_id: UUID, email: str) -> None:
        await self._session.execute(insert(users).values(id=user_id, email=email))

    async def email_for(self, user_id: UUID) -> str:
        result = await self._session.execute(
            select(users.c.email).where(users.c.id == user_id)
        )
        return str(result.scalar_one())
