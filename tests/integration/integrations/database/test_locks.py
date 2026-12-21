import asyncio
from collections.abc import Callable
from contextlib import nullcontext

import pytest
from dishka import Scope
from fastapi import FastAPI
from sqlalchemy import text

from fastapi_canon import Composition
from fastapi_canon.integrations import AppIntegrations
from fastapi_canon.integrations.database import (
    AcquireTransactionLock,
    Database,
)


@pytest.mark.parametrize("outcome", ["commit", "rollback", "cancel"])
async def test_postgres_advisory_lock_follows_its_scoped_transaction(
    database: Database, outcome: str
) -> None:
    class Abort(Exception):
        pass

    async with asyncio.timeout(15), database.open_engine() as observer_engine:
        if observer_engine.dialect.name != "postgresql":
            pytest.skip("Cross-process advisory lock semantics require PostgreSQL")
        app = Composition(integrations=AppIntegrations(database=database)).build(
            FastAPI()
        )
        async with (
            app.router.lifespan_context(app),
            observer_engine.begin() as observer,
        ):
            expected = (
                pytest.raises(Abort)
                if outcome == "rollback"
                else pytest.raises(asyncio.CancelledError)
                if outcome == "cancel"
                else nullcontext()
            )
            with expected:
                async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
                    acquire_lock = await scope.get(AcquireTransactionLock)
                    await acquire_lock(-1234567890123)
                    assert (
                        await observer.scalar(
                            text("SELECT pg_try_advisory_xact_lock(-1234567890123)")
                        )
                        is False
                    )
                    if outcome == "rollback":
                        raise Abort()
                    if outcome == "cancel":
                        raise asyncio.CancelledError()
            assert (
                await observer.scalar(
                    text("SELECT pg_try_advisory_xact_lock(-1234567890123)")
                )
                is True
            )


@pytest.mark.parametrize(
    "factory", [Database, Database.for_test], ids=["configured", "for-test"]
)
async def test_sqlite_advisory_lock_omission_requires_explicit_configuration(
    factory: Callable[..., Database],
) -> None:
    database = factory(url="sqlite://")
    app = Composition(integrations=AppIntegrations(database=database)).build(FastAPI())
    async with (
        asyncio.timeout(10),
        app.router.lifespan_context(app),
        app.state.dishka_container(scope=Scope.REQUEST) as scope,
    ):
        locks = await scope.get(AcquireTransactionLock)
        with pytest.raises(NotImplementedError, match="require PostgreSQL"):
            await locks(123)
    explicit = factory(url="sqlite://", sqlite_advisory_locks="ignore")
    permitted = Composition(integrations=AppIntegrations(database=explicit)).build(
        FastAPI()
    )
    async with (
        asyncio.timeout(10),
        permitted.router.lifespan_context(permitted),
        permitted.state.dishka_container(scope=Scope.REQUEST) as scope,
    ):
        locks = await scope.get(AcquireTransactionLock)
        assert await locks(123) is None
