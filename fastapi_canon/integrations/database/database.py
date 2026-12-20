from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    asynccontextmanager,
    nullcontext,
)
from dataclasses import dataclass
from functools import partial
from typing import Any, ClassVar

from anyio import CancelScope
from dishka import AsyncContainer, Provider, Scope, provide
from fastapi import FastAPI
from sqlalchemy import (
    URL,
    Connection,
    MetaData,
    Table,
    event,
    inspect,
    make_url,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.schema import Sequence as SqlSequence

from fastapi_canon.composition.feature import Feature, validate_unique_feature_names
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationError,
    Parts,
    ProviderContext,
)
from fastapi_canon.integrations.database.locks import (
    AcquireTransactionLock,
    SqliteLockPolicy,
)
from fastapi_canon.integrations.database.migrations import AlembicMigrations
from fastapi_canon.integrations.database.schema import DatabaseSchema, compose_schema
from fastapi_canon.integrations.database.testing import (
    postgres_test_engine,
    sqlite_test_url,
)


class Database(Integration):
    def __init__(
        self,
        *,
        url: str | URL,
        session_class: type[AsyncSession] = AsyncSession,
        engine_options: Mapping[str, Any] | None = None,
        migrations: AlembicMigrations | None = None,
        schema_features: Sequence[Feature] | None = None,
        check_migrations_on_startup: bool = True,
        engine_context: Callable[[AsyncEngine], AbstractContextManager[object]]
        | None = None,
        sqlite_advisory_locks: SqliteLockPolicy = "error",
    ) -> None:
        normalized = make_url(url)
        drivers = {
            "sqlite": "sqlite+aiosqlite",
            "postgresql": "postgresql+asyncpg",
            "postgres": "postgresql+asyncpg",
            "postgresql+psycopg": "postgresql+asyncpg",
            "postgresql+psycopg2": "postgresql+asyncpg",
            "sqlite+pysqlite": "sqlite+aiosqlite",
        }
        normalized = normalized.set(
            drivername=drivers.get(normalized.drivername, normalized.drivername)
        )
        if normalized.drivername not in {"sqlite+aiosqlite", "postgresql+asyncpg"}:
            raise ValueError(
                "Database supports sqlite+aiosqlite and postgresql+asyncpg"
            )
        if not issubclass(session_class, AsyncSession):
            raise TypeError("session_class must inherit SQLAlchemy AsyncSession")
        self._url = normalized
        self._engine_options = dict(
            engine_options if engine_options is not None else {}
        )
        if (
            normalized.get_backend_name() == "sqlite"
            and "isolation_level" in self._engine_options
        ):
            raise ValueError(
                "Database manages SQLite transaction control; omit isolation_level"
            )
        self._migrations = migrations
        self._declared = _declared_tables(schema_features)
        self._testing = False
        self._check_migrations_on_startup = check_migrations_on_startup
        self._engine_context = engine_context
        if sqlite_advisory_locks not in {"error", "ignore"}:
            raise ValueError("sqlite_advisory_locks must be 'error' or 'ignore'")
        self._session_class = session_class
        self._sqlite_advisory_locks = sqlite_advisory_locks

    @classmethod
    def for_test(
        cls,
        *,
        url: str | URL = "sqlite://",
        session_class: type[AsyncSession] = AsyncSession,
        sqlite_advisory_locks: SqliteLockPolicy = "error",
    ) -> Database:
        database = cls(
            url=url,
            session_class=session_class,
            sqlite_advisory_locks=sqlite_advisory_locks,
        )
        target = database._url
        if target.get_backend_name() == "sqlite" and (
            target.database not in {None, "", ":memory:"} or target.query
        ):
            raise ValueError(
                "Database.for_test manages its own SQLite file. "
                "Use sqlite:// or a PostgreSQL test URL."
            )
        database._testing = True
        return database

    @property
    def migrations(self) -> AlembicMigrations | None:
        return self.resolve(()).migrations

    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        schema = self.resolve(context.parts).schema if self._testing else None
        if schema is not None and any(
            table.schema is not None for table in schema.metadata.tables.values()
        ):
            raise IntegrationError(
                "canon.database.E001",
                "Database.for_test requires tables without explicit schema names",
                "Use unqualified tables or supply a dedicated test Database.",
            )
        return (
            _DatabaseProvider(
                self,
                self._session_class,
                self._sqlite_advisory_locks,
                test_schema=schema,
            ),
        )

    def prepare(self, context: IntegrationContext) -> Installer | None:
        if self._testing:
            return None
        installed = self.resolve(context.parts)
        return Installer(partial(self._install, installed), before_features=True)

    def resolve(self, parts: Parts[Tables]) -> InstalledDatabase:
        migrations = self._migrations
        schema = compose_schema(
            _tables(parts),
            declared=self._declared,
            metadata=migrations.metadata if migrations is not None else None,
        )
        if (
            migrations is not None
            and migrations.metadata is None
            and schema is not None
        ):
            migrations = migrations.with_metadata(schema.metadata)
        return InstalledDatabase(self, migrations, schema)

    @asynccontextmanager
    async def open_engine(self) -> AsyncGenerator[AsyncEngine]:
        if self._testing and self._url.get_backend_name() == "postgresql":
            async with postgres_test_engine(self._url) as isolated:
                yield isolated
            return
        with (
            sqlite_test_url(self._url)
            if self._testing
            else nullcontext(self._url) as url
        ):
            engine = create_async_engine(url, **self._engine_options)
            try:
                if engine.dialect.name == "sqlite":
                    event.listen(engine.sync_engine, "connect", _configure_sqlite)
                    event.listen(engine.sync_engine, "begin", _begin_sqlite)
                with (
                    self._engine_context(engine)
                    if self._engine_context is not None
                    else nullcontext()
                ):
                    yield engine
            finally:
                with CancelScope(shield=True):
                    await engine.dispose()

    def _install(
        self,
        installed: InstalledDatabase,
        app: FastAPI,
        container: AsyncContainer | None,
    ) -> Callable[[FastAPI], AbstractAsyncContextManager[None]] | None:
        setattr(app.state, _INSTALLED_KEY, installed)
        migrations = installed.migrations
        if (
            migrations is None
            or container is None
            or not self._check_migrations_on_startup
        ):
            return None

        @asynccontextmanager
        async def check_revisions(app: FastAPI) -> AsyncGenerator[None]:
            engine = await container.get(AsyncEngine)
            await migrations.require_current(engine)
            yield

        return check_revisions


@dataclass(frozen=True, slots=True, init=False)
class Tables:
    integration: ClassVar[type[Integration]] = Database
    tables: tuple[Table, ...]

    def __init__(self, model: object, /, *more_models: object) -> None:
        tables = tuple(_table(item) for item in (model, *more_models))
        keys = {table.key for table in tables}
        if len(keys) != len(tables):
            raise FeatureConfigurationError("Tables must name each table once")
        object.__setattr__(self, "tables", tables)


@dataclass(frozen=True, slots=True)
class InstalledDatabase:
    database: Database
    migrations: AlembicMigrations | None
    schema: DatabaseSchema | None


def installed_database(app: FastAPI) -> InstalledDatabase | None:
    installed = getattr(app.state, _INSTALLED_KEY, None)
    return installed if isinstance(installed, InstalledDatabase) else None


class _DatabaseProvider(Provider):
    scope = Scope.APP

    def __init__(
        self,
        database: Database,
        session_class: type[AsyncSession],
        sqlite_locks: SqliteLockPolicy,
        *,
        test_schema: DatabaseSchema | None,
    ) -> None:
        super().__init__()
        self._database = database
        self._session_class = session_class
        self._sqlite_locks = sqlite_locks
        self._test_schema = test_schema
        self.provide(self._session, provides=session_class, scope=Scope.REQUEST)
        if session_class is not AsyncSession:
            self.alias(session_class, provides=AsyncSession)
            self.alias(
                async_sessionmaker[AsyncSession],
                provides=async_sessionmaker[session_class],  # type: ignore[valid-type]  # The runtime session class forms a Dishka key.
            )

    @provide
    async def engine(self) -> AsyncGenerator[AsyncEngine]:
        async with self._database.open_engine() as engine:
            if self._test_schema is not None:
                async with engine.begin() as connection:
                    metadata = self._test_schema.metadata
                    await connection.run_sync(
                        metadata.create_all,
                        checkfirst=_may_create_shared_objects(metadata),
                    )
            yield engine

    @provide
    def session_factory(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        return async_sessionmaker(
            engine,
            class_=self._session_class,
            expire_on_commit=False,
            close_resets_only=False,
        )

    @provide(scope=Scope.REQUEST)
    def transaction_locks(self, session: AsyncSession) -> AcquireTransactionLock:
        return AcquireTransactionLock(session, sqlite=self._sqlite_locks)

    async def _session(
        self, factory: async_sessionmaker[AsyncSession]
    ) -> AsyncGenerator[AsyncSession, BaseException | None]:
        session = factory()
        try:
            exception = yield session
            if exception is None:
                await session.commit()
            else:
                with CancelScope(shield=True):
                    await session.rollback()
        except BaseException:
            with CancelScope(shield=True):
                await session.rollback()
            raise
        finally:
            with CancelScope(shield=True):
                await session.close()


_INSTALLED_KEY = "_fastapi_canon_database"


def _may_create_shared_objects(metadata: MetaData) -> bool:
    return bool(metadata.dispatch.before_create) or any(
        isinstance(column.default, SqlSequence) and column.default.schema is not None
        for table in metadata.tables.values()
        for column in table.columns
    )


def _declared_tables(features: Sequence[Feature] | None) -> Parts[Table] | None:
    if features is None:
        return None
    validate_unique_feature_names(tuple(features))
    parts = tuple(
        (feature.name, part)
        for feature in features
        for part in feature.integrations
        if isinstance(part, Tables)
    )
    return _tables(parts)


def _tables(parts: Parts[Tables]) -> Parts[Table]:
    return tuple((feature, table) for feature, part in parts for table in part.tables)


def _table(model: object) -> Table:
    if isinstance(model, Table):
        return model
    table = getattr(inspect(model, raiseerr=False), "local_table", None)
    if not isinstance(table, Table):
        raise FeatureConfigurationError(
            f"Tables expects mapped classes or Table objects, got {model!r}"
        )
    return table


def _configure_sqlite(connection: Any, record: object) -> None:
    del record
    connection.isolation_level = None
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def _begin_sqlite(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN")
