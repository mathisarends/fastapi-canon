# 9. Database

Let Canon own the engine, per-request transactions and Alembic migrations.
Install `fastapi-canon[postgres,migrations]` or `fastapi-canon[sqlite,migrations]`;
add `sqlmodel` for SQLModel sessions.

## Configuration and ownership

```python
from fastapi_canon.integrations.database import AlembicMigrations, Database, Tables

database = Database(
    url=settings.database_url,
    migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
)

orders = Feature(
    name="orders",
    routers=[router],
    providers=[OrderProvider],
    integrations=[Tables(OrderRow, OrderLineRow)],
)
app = Composition(features=[orders], integrations=[database]).build(FastAPI())
```

Each feature contributes its tables. `postgresql://` and `sqlite://` URLs select
asyncpg and aiosqlite. The engine is created lazily and disposed on shutdown;
models, SQL and migration history stay yours. Startup checks that the database
is migrated but never migrates it.

| Option | Use |
| --- | --- |
| `engine_options={...}` | SQLAlchemy engine options such as `pool_size` |
| `session_class=` | `sqlmodel.ext.asyncio.session.AsyncSession` for SQLModel |
| `check_migrations_on_startup=False` | when deployments check migrations separately |
| `engine_context=` | attach engine listeners for the engine's lifetime |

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

Repositories take an `AsyncSession`. Every dependency in a request shares it.
The request commits on success and rolls back when an exception escapes,
including declared errors.

## Short scopes for workers and streams

Long-running work must not hold a request session. Inject a `Scoped` use case,
and each call gets its own session and transaction:

```python
class TurnProvider(Provider):
    prepare_turn = provide(PrepareTurn, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    def prepare(self, container: AsyncContainer) -> Scoped[PrepareTurn]:
        return Scoped(container, PrepareTurn)


async def process_turn(
    turn_id: str, prepare: Scoped[PrepareTurn], engine: TurnEngine
) -> None:
    plan = await prepare(turn_id)  # commits and closes its session
    await engine.run(plan)  # no database connection held here
```

Use `ServiceScope` when several calls must share one transaction:
`async with service_scope() as service: ...`.

### Authenticated streams

Unreleased. On a router with [`requires=signed_in`](05-composition.md#access-gates),
inject the factory directly into the SSE or WebSocket handler. Each call opens
a fresh REQUEST scope with the same verified actor.

```python
class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)

    @provide(scope=Scope.APP)
    def tasks(self, container: AsyncContainer) -> ServiceScope[TaskService]:
        return ServiceScope(container, TaskService)


router = APIRouter(prefix="/tasks", requires=signed_in)
channel = WebSocketChannel(namespace="tasks")


@router.get("/recent", response_class=EventSourceResponse)
@channel.stream()
async def recent(
    tasks: Inject[ServiceScope[TaskService]],
) -> AsyncIterator[TaskResponse]:
    async with tasks() as service:
        items = await service.list_recent()
    for task in items:
        yield to_response(task)


router.include_channel(channel, path="/rpc")
```

Close the scope before yielding or waiting for the next message. The factory
carries verified identities only. Recheck changing permissions in the service.
Directly injected `Scoped[T]` works the same way. [Workers](13-workers.md)
receive no request identity. Pass business IDs in the job.

## Transactional outbox

**Unreleased.** Schedule a command explicitly in the same transaction as the
business change. Define the command and a `StudyJobs.enqueue` port in your
application. Bind this adapter at REQUEST scope alongside the repository.

```python
from fastapi_canon.integrations.database import Outbox

study_jobs = Outbox("study_jobs", RunStudy)


class SqlStudyJobs:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def enqueue(self, command: RunStudy) -> None:
        await study_jobs.enqueue(self.session, command)


@workers.consume(study_jobs, concurrency=4)
async def run(command: RunStudy, runner: Inject[StudyRunner]) -> None:
    await runner.run(command.study_id)
```

Call `await studies.save(study)` and `await jobs.enqueue(RunStudy(study.id))`
on the injected application ports. Both writes commit or roll back together.
Contribute `Tables(study_jobs.table)` and migrate it before starting
[workers](13-workers.md). Use one table per command type with PostgreSQL
or file-backed SQLite.

The claim transaction ends before execution. Canon renews the lease
(`lease_seconds=60`), deletes the row after successful scope cleanup and
reschedules failures (`retry_seconds=5`). Interrupted claims become available
when their lease expires. Delivery is **at least once**. Use a stable business
ID for idempotent effects. Retries have no attempt limit.

Run the [complete example](../examples/database/workers.py) with
`uv run python -m examples.database.workers`.

## Migrations

```toml
[tool.fastapi-canon.database]
target = "app.main:create_app"
```

```console
uv run fastapi-canon db init
uv run fastapi-canon db revision --autogenerate -m "create orders"
uv run fastapi-canon db upgrade head
uv run fastapi-canon db check
```

Revisions are ordinary Alembic files. Run `upgrade` once per deployment, before
the workers start.

## Locks

```python
await acquire_lock(allocation_key)  # an injected AcquireTransactionLock
```

On PostgreSQL this is a transaction advisory lock, released on commit or
rollback.

Runnable: [`examples/database`](../examples/database/README.md).

---

Previous: [8. File transfers](08-file-transfers.md) · [Learning path](README.md) · Next: [10. Observability](10-observability.md)
