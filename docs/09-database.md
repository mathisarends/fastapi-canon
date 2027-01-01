# 9. Database

One transaction per request on async SQLAlchemy or SQLModel. Install
`fastapi-canon[postgres]` or `fastapi-canon[sqlite]`.

## Configuration and ownership

```python
from fastapi_canon.integrations.database import Database, Tables

database = Database(url=settings.database_url)

orders = Feature(
    name="orders",
    routers=[router],
    providers=[OrderProvider],
    integrations=[Tables(OrderRow, OrderLineRow)],
)
app = Application(features=[orders], integrations=[database])
```

| Option | Use |
| --- | --- |
| `url=ref(AppSettings).database_url` | Read the URL from [settings](05-composition.md#fail-fast-on-settings). Accepts `SecretStr`. |
| `engine_options={...}` | SQLAlchemy engine options such as `pool_size`. Values may be references. |
| `session_class=` | `sqlmodel.ext.asyncio.session.AsyncSession` for SQLModel |
| `engine_context=` | attach engine listeners for the engine's lifetime |

Canon opens the engine on demand and disposes it at shutdown. It never
creates tables. [Migrate them](#create-tables-with-alembic) before starting workers.

If another app installs only some features, declare all table owners:

```python
database = Database(
    url=settings.database_url,
    schema_features=[accounts, orders, payments],
)
payments_only = Application(features=[payments], integrations=[database])
```

List owners and foreign keys offline. Set a default target in `fastapi-canon.toml`:

```toml
[database]
app = "app.main:create_app"
```

```console
fastapi-canon db tables
```

### Create tables with Alembic

```console
uv add alembic
uv run alembic init --template async migrations
```

In `migrations/env.py`, replace `target_metadata = None`:

```python
from app.models import Base  # import every module that defines tables
from app.settings import settings

# Use an async driver: postgresql+asyncpg:// or sqlite+aiosqlite://
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
target_metadata = Base.metadata
```

```console
uv run alembic revision --autogenerate -m "create orders"
uv run alembic upgrade head
```

## One transaction per request

```python
class OrderProvider(Provider):
    scope = Scope.REQUEST
    repository = provide(SqlOrderRepository, provides=OrderRepository)
    service = provide(OrderService)


@router.post("/orders", status_code=201)
async def create_order(
    command: CreateOrder, service: Inject[OrderService]
) -> OrderView:
    return await service.create(command)
```

Repositories take an `AsyncSession`. The request commits on success and rolls back when an
exception escapes, including declared errors.

### Keep a write when you raise

The inner transaction commits when the block exits successfully.

```python
@router.post("/connections/{connection_id}/use", raises=[connection_revoked])
async def use(
    connection_id: int, revocations: Inject[Scoped[RevokeConnection]]
) -> None:
    async with revocations.open() as revoke:
        await revoke(connection_id)
    raise ConnectionRevoked
```

## Short scopes for workers and streams

Use `Inject[T]` for the current scope. With `Inject[Scoped[T]]`, each `.open()` block
gets a fresh REQUEST scope. Calls inside the block share a transaction.

```python
from dishka import Provider, Scope, provide
from fastapi_canon import Inject, Scoped


class TurnService:
    def __init__(self, turns: TurnRepository) -> None:
        self.turns = turns

    async def prepare(self, turn_id: str) -> TurnPlan:
        return await self.turns.prepare(turn_id)


class TurnProvider(Provider):
    service = provide(TurnService, scope=Scope.REQUEST)


@background.on(TurnRequested)
async def process_turn(
    event: TurnRequested,
    turns: Inject[Scoped[TurnService]],
    engine: Inject[TurnEngine],
) -> None:
    async with turns.open() as service:
        plan = await service.prepare(event.turn_id)
    await engine.run(plan)
```

Return data you can use after the session closes.

### Authenticated streams

Each block keeps the [signed-in user](15-authentication.md).

```python
from fastapi_canon import Scoped


class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)


tasks = Router(namespace="tasks")
router = Router(prefix="/tasks", requires=signed_in, include=[tasks])


@router.sse.get("/recent")
@tasks.ws.stream()
async def recent(
    tasks: Inject[Scoped[TaskService]],
) -> AsyncIterator[TaskResponse]:
    async with tasks.open() as service:
        items = await service.list_recent()
    for task in items:
        yield to_response(task)
```

Close the scope before yielding.

## Transactional outbox

Save a change and its event in one transaction:

```python
@dataclass(frozen=True, slots=True)
class DeleteProject:
    projects: Projects
    events: ProjectEvents

    async def __call__(self, project_id: int) -> bool:
        storage_id = await self.projects.delete(project_id)
        if storage_id is None:
            return False
        await self.events.enqueue(ProjectDeleted(storage_id))
        return True
```

A [background job](13-background.md#consume-an-outbox) reads the events after the commit. A crash
can repeat an effect, so make handlers idempotent.

## Isolated tests

```python
app = application.for_test(
    features=["accounts", "orders"],
    integrations=[Database.for_test()],
).build()

with TestClient(app) as client:
    response = client.get("/orders")
```

| Database | Isolation |
| --- | --- |
| `Database.for_test()` | A temporary SQLite file |
| `Database.for_test(flatten_schemas=True)` | The same for models with named schemas |
| `Database.for_test(url=test_url)` | A private PostgreSQL schema per engine |

Close transactions before teardown. `SchemaCleanupError` names a schema that remains.
`DatabaseStateError` reports lifecycle mistakes.

## Locks

```python
await acquire_lock(allocation_key)  # an injected AcquireTransactionLock
```

A PostgreSQL advisory lock, held until the transaction ends. In SQLite tests, pass
`Database.for_test(sqlite_advisory_locks="ignore")`.

---

Previous: [8. File transfers](08-file-transfers.md) · [Docs](README.md) · Next: [10. Observability](10-observability.md)
