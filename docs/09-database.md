# 9. Database

One transaction per request on async SQLAlchemy or SQLModel. Install
`fastapi-canon[postgres,migrations]` or `fastapi-canon[sqlite,migrations]`.

## Configuration and ownership

```python
from fastapi_canon.integrations import AlembicMigrations, Database

database = Database(
    url=settings.database_url,
    migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
)

orders = Feature(
    name="orders",
    routers=[router],
    providers=[OrderProvider],
    tables=[OrderRow, OrderLineRow],
)
app = Composition(features=[orders], database=database).build(FastAPI())
```

| Option | Use |
| --- | --- |
| `engine_options={...}` | SQLAlchemy engine options such as `pool_size` |
| `session_class=` | `sqlmodel.ext.asyncio.session.AsyncSession` for SQLModel |
| `check_migrations_on_startup=False` | when deployments check migrations separately |
| `engine_context=` | attach engine listeners for the engine's lifetime |

Canon opens the engine on demand and disposes it at shutdown. Startup checks
[migrations](17-database-migrations.md) without applying them.

If another app installs only some features, declare all table owners:

```python
database = Database(
    url=settings.database_url,
    schema_features=[accounts, orders, payments],
    migrations=migrations,
)
payments_only = Composition(features=[payments], database=database)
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

A `Scoped[T]` use case commits before it returns:

```python
@router.post("/connections/{connection_id}/use", raises=[connection_revoked])
async def use(connection_id: int, revoke: Inject[Scoped[RevokeConnection]]) -> None:
    await revoke(connection_id)
    raise ConnectionRevoked
```

## Short scopes for workers and streams

Inject `Scoped[T]` to run an async callable in its own transaction and release the connection:

```python
from dishka import Provider, Scope, provide
from fastapi_canon import Inject, Scoped


class PrepareTurn:
    def __init__(self, turns: TurnRepository) -> None:
        self.turns = turns

    async def __call__(self, turn_id: str) -> TurnPlan:
        return await self.turns.prepare(turn_id)


class TurnProvider(Provider):
    prepare_turn = provide(PrepareTurn, scope=Scope.REQUEST)


@background.on(TurnRequested)
async def process_turn(
    event: TurnRequested,
    prepare: Inject[Scoped[PrepareTurn]],
    engine: Inject[TurnEngine],
) -> None:
    plan = await prepare(event.turn_id)
    await engine.run(plan)
```

Return data you can use after the session closes.

### Authenticated streams

`ServiceScope[T]` shares one transaction across several calls. Both keep the
[signed-in user](15-authentication.md).

```python
from fastapi_canon import ServiceScope


class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)


tasks = Router(namespace="tasks")
router = Router(prefix="/tasks", requires=signed_in, include=[tasks])


@router.get("/recent", response_class=EventSourceResponse)
@tasks.ws.stream()
async def recent(
    tasks: Inject[ServiceScope[TaskService]],
) -> AsyncIterator[TaskResponse]:
    async with tasks() as service:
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
Runnable: `uv run python -m examples.database.outbox`.

## Isolated tests

```python
app = composition.for_test(
    features=["accounts", "orders"],
    database=Database.for_test(),
).build(FastAPI())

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

Runnable: [`examples/database`](../examples/database/README.md)

---

Previous: [8. File transfers](08-file-transfers.md) · [Docs](README.md) · Next: [10. Observability](10-observability.md)
