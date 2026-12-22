from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon.errors import ConfigurationError

type SqliteLockPolicy = Literal["error", "ignore"]


class AcquireTransactionLock:
    def __init__(
        self, session: AsyncSession, *, sqlite: SqliteLockPolicy = "error"
    ) -> None:
        validate_lock_policy(sqlite)
        self._session = session
        self._sqlite = sqlite

    async def __call__(self, key: int) -> None:
        if type(key) is not int or not -(2**63) <= key < 2**63:
            raise ConfigurationError(
                "Advisory lock key must be a signed 64-bit integer"
            )
        dialect = self._session.get_bind().dialect.name
        if dialect == "sqlite" and self._sqlite == "ignore":
            return
        if dialect != "postgresql":
            raise NotImplementedError(
                "Advisory transaction locks require PostgreSQL; "
                "SQLite offers no equivalent guarantee"
            )
        connection = await self._session.connection()
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": key}
        )


def validate_lock_policy(policy: object) -> None:
    if policy not in {"error", "ignore"}:
        raise ConfigurationError("sqlite lock policy must be 'error' or 'ignore'")
