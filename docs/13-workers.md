# 13. Workers

**Unreleased.** Declare background work alongside a feature's routes. Choose
which processes run it when you start the application.

```python
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Workers

workers = Workers()


@workers.every(seconds=15)
async def reconcile() -> None:
    print("Checking inventory")


feature = Feature(name="inventory", workers=[workers])
composition = Composition(features=[feature])
app = composition.build(FastAPI(), workers=True)
```

Omit `workers=True` for HTTP only. Run `await composition.run_workers()` in a
separate process to use the same providers without starting FastAPI or feature
lifespans. Startup checks such as the database migration check don't run there.
Building and checking validate dependencies without starting jobs.

| Decorator | Execution | Dishka scope |
| --- | --- | --- |
| `@workers.worker()` | One call per start, for example a listener | APP |
| `@workers.every(seconds=15)` | Immediately, then 15 seconds after each pass ends | Fresh REQUEST per pass |
| `@workers.consume(source)` | One call per claimed item | Fresh REQUEST per item |

Use `Inject[T]` for services. Workers have no HTTP request or authenticated
identity. Pass any required business IDs in the job and load the state in
the handler. Keep
[database transactions short](09-database.md#short-scopes-for-workers-and-streams).

Periodic and consumer errors are logged and the loop continues. With
`workers=True`, a failed listener is logged and restarts after one second while
the app keeps serving. In a separate process it cancels the other jobs and
raises, so your process supervisor can restart them. Shutdown cancels and
awaits tasks before closing services. Let cancellation propagate.

## Consume an outbox

An HTTP request or WebSocket RPC can save an agent run and enqueue its ID
[in one transaction](09-database.md#transactional-outbox). Adapt your
application's `RunOutbox` to a worker with an async generator.

```python
async def next_run(outbox: Inject[RunOutbox]) -> AsyncIterator[StartRun | None]:
    async with outbox.claim() as command:
        yield command


@workers.consume(next_run)
async def start_run(command: StartRun, runner: Inject[Runner]) -> None:
    await runner.start_once(command.run_id)
```

The handler's REQUEST scope closes before `claim()` exits. Acknowledge on
success and leave failed or interrupted runs available for retry. Your
application controls claims, retries and deduplication by run ID.

## Consume an existing queue

A reservation table can already be the queue. This example adapts a browser
scheduler that owns the reservation, retry and recovery policy.

```python
scheduler = Workers()


def dispatch_signal(wakeups: Inject[Wakeups]) -> asyncio.Event:
    return wakeups.dispatch


async def claim(
    in_flight: frozenset[UUID],
    repository: Inject[SqlSessionRequestRepository],
    provisioner: Inject[BrowserProvisioner],
) -> Reservation | None:
    return await repository.claim(provisioner, in_flight=in_flight)


@scheduler.consume(
    claim,
    key=lambda item: item.request.id,
    concurrency=4,
    poll_seconds=5,
    wakeup=dispatch_signal,
)
async def start(item: Reservation, provision: Inject[ProvisionBrowser]) -> None:
    await provision(item)
```

Canon serializes claims while capacity remains. With `key=`, the first
argument is the set of locally busy keys. Otherwise the source takes only
injected services. An async function returns an item or `None`. An async
generator can yield once and handle completion or failure after the handler's
scope closes.

A failed item doesn't delay the next claim. The source decides when that item
becomes available again, for example with a `retry_at` column. A failed claim
is retried after `poll_seconds` or a wakeup.

Sources and wakeup factories use APP services. Give each loop its own
`asyncio.Event`. A signal during a claim or periodic pass requests another
pass. An empty queue otherwise waits up to `poll_seconds` (default 1).
Concurrency defaults to one per consumer.

## Scale across processes

Every replica runs its enabled workers. For a single scheduler, keep the
election in your infrastructure. After acquiring leadership, reconcile
committed reservations before starting the group. In the browser example,
run this **inside the existing election loop** with an APP container.

```python
await repository.reconcile(provisioner.slots())
async with asyncio.TaskGroup() as group:
    group.create_task(watch_leadership(connection))
    group.create_task(scheduler.run(container))
```

Have the watcher raise on leadership loss to cancel the group. Keep ownership
checks in the repository. Leave this group out of automatic startup.
For independent consumers across replicas, use atomic database claims.

---

Previous: [12. MCP](12-mcp.md) · [Learning path](README.md) · Next: [20. Routers](20-routers.md)
