from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import (
    AbstractContextManager,
    asynccontextmanager,
    nullcontext,
)
from copy import copy
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple, Protocol, Self

from anyio import CancelScope
from dishka import AsyncContainer, Provider, Scope, provide
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import (
    URL,
    Connection,
    Table,
    event,
    inspect,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Installer,
    Integration,
    IntegrationContext,
    IntegrationPart,
    IntegrationRoute,
    Parts,
    ProviderContext,
    RouteContext,
)
from fastapi_canon.references import (
    FieldRef,
    ReadSetting,
    field_references,
    setting_value,
)

from .locks import (
    AcquireTransactionLock,
    SqliteLockPolicy,
    validate_lock_policy,
)
from .schema import DatabaseSchema, compose_schema
from .streams import check_stream_sessions
from .testing import (
    TestSchema,
    postgres_test_engine,
    prepare_test_schema,
    sqlite_test_url,
)
from .urls import declared_url, setting_url


class SchemaFeature(Protocol):
    """A feature whose integration parts can declare database tables."""

    @property
    def name(self) -> str:
        """Feature name that owns the declared tables."""

    @property
    def all_integrations(self) -> Sequence[IntegrationPart]:
        """Integration parts, including declared tables."""


class Database(Integration):
    supports_worker: ClassVar[bool] = True

    def __init__(
        self,
        *,
        url: str | URL | SecretStr,
        session_class: type[AsyncSession] = AsyncSession,
        engine_options: Mapping[str, Any] | None = None,
        schema_features: Sequence[SchemaFeature] | None = None,
        engine_context: Callable[[AsyncEngine], AbstractContextManager[object]]
        | None = None,
        sqlite_advisory_locks: SqliteLockPolicy = "error",
    ) -> None:
        self._url = declared_url(url)
        _require_session_class(session_class)
        _validate_engine_options(self._url, engine_options)
        self._engine_options = (
            dict(engine_options) if engine_options is not None else {}
        )
        self._declared = _declared_tables(schema_features)
        self._testing = False
        self._flatten_schemas = False
        self._engine_context = engine_context
        validate_lock_policy(sqlite_advisory_locks)
        self._session_class = session_class
        self._sqlite_advisory_locks = sqlite_advisory_locks

    @classmethod
    def for_test(
        cls,
        *,
        url: str | URL = "sqlite://",
        session_class: type[AsyncSession] = AsyncSession,
        sqlite_advisory_locks: SqliteLockPolicy = "error",
        flatten_schemas: bool = False,
    ) -> Self:
        database = cls(
            url=url,
            session_class=session_class,
            sqlite_advisory_locks=sqlite_advisory_locks,
        )
        target = database._target
        sqlite = target.get_backend_name() == "sqlite"
        if flatten_schemas and not sqlite:
            raise ConfigurationError(
                "flatten_schemas is only available for SQLite tests"
            )
        if sqlite and (target.database not in {None, "", ":memory:"} or target.query):
            raise ConfigurationError(
                "Database.for_test manages its own SQLite file. "
                "Use sqlite:// or a PostgreSQL test URL."
            )
        database._testing = True
        database._flatten_schemas = flatten_schemas
        return database

    @property
    def referenced_settings(self) -> tuple[FieldRef, ...]:
        return field_references((self._url, *self._engine_options.values()))

    def with_settings(self, read: ReadSetting) -> Self:
        if not self.referenced_settings:
            return self
        database = copy(self)
        if isinstance(self._url, FieldRef):
            database._url = setting_url(self._url, read(self._url))
        database._engine_options = {
            name: setting_value(option, read)
            for name, option in self._engine_options.items()
        }
        _validate_engine_options(database._target, database._engine_options)
        return database

    def providers(self, context: ProviderContext) -> Sequence[Provider]:
        schema = self._schema(context.parts) if self._testing else None
        test_schema = (
            prepare_test_schema(schema, flatten_schemas=self._flatten_schemas)
            if schema is not None
            else None
        )
        return (
            _DatabaseProvider(
                self,
                self._session_class,
                self._sqlite_advisory_locks,
                test_schema=test_schema,
            ),
        )

    def prepare(self, context: IntegrationContext) -> Installer | None:
        if self._testing:
            return None
        tables = self._table_info(context.parts)

        def install(app: FastAPI, _container: AsyncContainer | None) -> None:
            setattr(app.state, _TABLES_KEY, tables)

        return Installer(install)

    def check_route(self, route: IntegrationRoute, context: RouteContext) -> None:
        check_stream_sessions(route, context)

    def _schema(self, parts: Parts[Tables]) -> DatabaseSchema | None:
        return compose_schema(_tables(parts), declared=self._declared)

    def _table_info(self, parts: Parts[Tables]) -> tuple[TableInfo, ...]:
        schema = self._schema(parts)
        if schema is None:
            return ()
        return tuple(
            TableInfo(
                schema.owners[name],
                name,
                tuple(sorted(key.target_fullname for key in table.foreign_keys)),
            )
            for name, table in sorted(schema.metadata.tables.items())
        )

    @asynccontextmanager
    async def open_engine(self) -> AsyncGenerator[AsyncEngine]:
        target = self._target
        if self._testing and target.get_backend_name() == "postgresql":
            async with postgres_test_engine(target) as isolated:
                yield isolated
            return
        with sqlite_test_url(target) if self._testing else nullcontext(target) as url:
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

    @property
    def _target(self) -> URL:
        if isinstance(self._url, FieldRef):
            raise ConfigurationError(
                f"Database reads {self._url.label}. Pass it to an Application or "
                "Worker, which loads the settings first."
            )
        return self._url


class TableInfo(NamedTuple):
    feature: str
    name: str
    references: tuple[str, ...]


def table_rows(target: Database | FastAPI) -> tuple[TableInfo, ...]:
    tables = (
        target._table_info(())
        if isinstance(target, Database)
        else getattr(target.state, _TABLES_KEY, None)
    )
    if tables is None:
        raise ConfigurationError(
            "Target an Application or a factory that enables one Database"
        )
    if not tables:
        raise ConfigurationError(
            "No tables declared. Target the app or specify schema_features."
        )
    return tables


class _DatabaseProvider(Provider):
    scope = Scope.APP

    def __init__(
        self,
        database: Database,
        session_class: type[AsyncSession],
        sqlite_locks: SqliteLockPolicy,
        *,
        test_schema: TestSchema | None,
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
    async def engine(self, container: AsyncContainer) -> AsyncGenerator[AsyncEngine]:
        database = self._database.with_settings(
            lambda field: getattr(container.get_sync(field.model), field.name)
        )
        async with database.open_engine() as engine:
            if self._test_schema is not None:
                await self._test_schema.create(engine)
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


_TABLES_KEY = "_fastapi_canon_database_tables"


@dataclass(frozen=True, slots=True, init=False)
class Tables:
    integration: ClassVar[type[Integration]] = Database
    models: tuple[type | Table, ...]

    def __init__(self, model: type | Table, /, *others: type | Table) -> None:
        object.__setattr__(self, "models", (model, *others))


def _declared_tables(
    features: Sequence[SchemaFeature] | None,
) -> Parts[Table] | None:
    if features is None:
        return None
    parts: list[tuple[str, Tables]] = []
    names: set[str] = set()
    for feature in features:
        if feature.name in names:
            msg = f"feature name {feature.name!r} is duplicated"
            raise FeatureConfigurationError(msg)
        names.add(feature.name)
        parts.extend(
            (feature.name, part)
            for part in feature.all_integrations
            if isinstance(part, Tables)
        )
    return _tables(tuple(parts))


def _tables(parts: Parts[Tables]) -> Parts[Table]:
    tables: list[tuple[str, Table]] = []
    for feature, part in parts:
        tables.extend(
            (feature, table) for table in _unique_tables(feature, part.models)
        )
    return tuple(tables)


def _unique_tables(feature: str, models: Sequence[object]) -> tuple[Table, ...]:
    tables = tuple(_table(feature, item) for item in models)
    keys = {table.key for table in tables}
    if len(keys) != len(tables):
        raise FeatureConfigurationError(
            f"feature {feature!r} tables must name each table once"
        )
    return tables


def _require_session_class(session_class: type[AsyncSession]) -> None:
    if not isinstance(session_class, type) or not issubclass(
        session_class, AsyncSession
    ):
        raise ConfigurationError("session_class must inherit SQLAlchemy AsyncSession")


def _validate_engine_options(
    url: URL | FieldRef, options: Mapping[str, Any] | None
) -> None:
    if (
        options is not None
        and not isinstance(url, FieldRef)
        and url.get_backend_name() == "sqlite"
        and "isolation_level" in options
    ):
        raise ConfigurationError(
            "Database manages SQLite transaction control; omit isolation_level"
        )


def _table(feature: str, model: object) -> Table:
    if isinstance(model, Table):
        return model
    table = getattr(inspect(model, raiseerr=False), "local_table", None)
    if not isinstance(table, Table):
        raise FeatureConfigurationError(
            f"feature {feature!r} tables expects mapped classes or Table objects, "
            f"got {model!r}"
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
