# 13. Background

Run periodic work, listeners and queue consumers next to your routes.

```python
from fastapi import FastAPI

from fastapi_canon import Background, Composition, Feature

background = Background()


@background.every(seconds=15)
async def reconcile() -> None:
    print("Checking inventory")


feature = Feature(name="inventory", jobs=[background])
composition = Composition(features=[feature])
app = composition.build(FastAPI())
```

Jobs start and stop with the app.

## Run jobs in their own process

`worker()` derives an app that runs only the named groups:

```python
# composition.py
composition = Composition(
    service="browser-api",
    features=[capacity, runs],  # with jobs=[capacity_jobs] and jobs=[reaper_jobs]
)
scheduler = composition.worker("browser-scheduler", jobs=[capacity_jobs, reaper_jobs])
```

```python
# app.py
app = composition.build(FastAPI(), jobs=[capacity_jobs])
```

```python
# worker.py
app = FastAPI()
app.include_router(health_router)
scheduler.build(app)
```

```console
uvicorn backend.app:app
uvicorn backend.worker:app --port 8001
fastapi-canon check composition --app backend.worker:app
```

| In the worker | Behavior |
| --- | --- |
| Feature routes, WebSockets, MCP, WebRTC | Not mounted |
| Providers, integrations, middleware, feature lifespans | Same as in the API |
| [Probes](05-composition.md#health-and-readiness-routes) you include | Use the composition's errors and logging |
| `check composition` | Checks the dependencies of the worker's own jobs |
| A failed `@background.task()` | The worker shuts down as on SIGTERM, then exits with code 1. In an API app, the listener restarts. |

`build(app, jobs=False)` starts no jobs. `uvicorn --workers N` starts them N times, in workers
and in an API with jobs.

## Declare a job

| Decorator | Runs | Dishka scope |
| --- | --- | --- |
| `@background.every(seconds=15)` | Now, then 15 seconds after each pass | REQUEST per pass |
| `@background.task()` | Once per start, such as a listener | APP |
| `@background.on(UserCreated)` | For each event of the group's source | REQUEST per event |
| `@background.consume(source)` | For each claimed item | REQUEST per item |

In a listener, inject [`Scoped[T]`](09-database.md#short-scopes-for-workers-and-streams) for
database work.

## Consume an outbox

The source yields events that were saved [with their change](09-database.md#transactional-outbox):

```python
from collections.abc import AsyncIterator

from fastapi_canon import Background, Inject


async def claim_user_event(
    events: Inject[UserEvents],
) -> AsyncIterator[UserCreated | None]:
    async with events.claim() as event:
        yield event


background = Background(source=claim_user_event)


@background.on(UserCreated)
async def welcome(event: UserCreated, send: Inject[SendWelcomeEmail]) -> None:
    await send(user_id=event.user_id)
```

Acknowledge in `claim()` only after a normal exit. A failing handler raises there, and a retry
runs all handlers again.

Runnable: `uv run --frozen python -m examples.background.app`

## Consume an existing queue

```python
scheduler = Background()


class Dispatch(asyncio.Event):
    pass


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
    wakeup=Dispatch,
)
async def start(item: Reservation, provision: Inject[ProvisionBrowser]) -> None:
    await provision(item)
```

- With `key=`, the source receives the keys already in flight.
- Return `None` when the queue is empty.
- Provide the `asyncio.Event` subclass at APP scope and call `set()` when work arrives.

| Option | Default | Effect |
| --- | --- | --- |
| `concurrency` | 1 | Items handled at the same time |
| `poll_seconds` | 1 | Longest wait on an empty queue |
| `wakeup` | None | Event subclass that ends the wait early |

## Read options from settings

```python
def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None


@background.every(seconds=refresh_interval)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()
```

`None` turns the job off.

## Failures and shutdown

Failed passes and items are logged with a [`job_id`](16-logging.md#correlate-background-jobs)
and the loop continues. A failed listener restarts in the API and
[stops a worker](#run-jobs-in-their-own-process).

Running work gets five seconds to finish at shutdown:

```python
app = composition.build(FastAPI(), grace_seconds=10)
```

Let `CancelledError` propagate.

### Threads and subprocesses

Cancellation cannot stop a thread. Run blocking work in a subprocess:

```python
@background.consume(claim_render)
async def render(job: RenderJob) -> None:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-i", job.source, job.target
    )
    try:
        await process.wait()
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
```

## Scale across processes

Every replica runs its jobs. Use atomic claims in the database, or run one scheduler inside
your leader election:

```python
await repository.reconcile(provisioner.slots())
async with asyncio.TaskGroup() as group:
    group.create_task(watch_leadership(connection))
    group.create_task(scheduler.run(container, grace_seconds=0))
```

---

Previous: [12. MCP](12-mcp.md) · [Docs](README.md) · Next: [14. Testing](14-testing.md)
