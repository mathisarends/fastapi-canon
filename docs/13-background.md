# 13. Background

Run periodic work, listeners and queue consumers next to your routes.

```python
from fastapi import FastAPI

from fastapi_canon import Background, Composition

background = Background()


@background.every(seconds=15)
async def reconcile() -> None:
    print("Checking inventory")


composition = Composition(background=[background])
app = composition.build(FastAPI())
```

Groups in `Composition(background=[...])` start and stop with the API.

## Declare workers

A worker runs its groups in its own process:

```python
composition = Composition(
    service="shop-api",
    features=[orders, stock],
    background=[refresh_cache],
    workers=[
        Worker("scheduler", background=[dispatch, reaper], leadership=scheduler_lock),
        Worker("runner", background=[runner], grace_seconds=drain_timeout),
    ],
)
app = composition.build(FastAPI())
```

```console
uv add "fastapi-canon[server]"
fastapi-canon serve --app shop.app:app
fastapi-canon worker scheduler --app shop.app:app
fastapi-canon worker runner --app shop.app:app
fastapi-canon check composition --app shop.app:app
```

Each process runs its listed groups. Start one command per replica.
The worker name identifies the service in logs.

| In a worker | Behavior |
| --- | --- |
| Feature routes, WebSockets, MCP, WebRTC | Not mounted |
| Providers, integrations, middleware, feature lifespans | Same as in the API |
| `fastapi-canon worker NAME` without routers | Opens no port. The app serves no OpenAPI schema or docs. |
| `routers=[probes]` | `fastapi-canon worker NAME --port 8001` serves them with Uvicorn |
| `grace_seconds=` | Seconds or a [settings callable](#read-options-from-settings), 5 by default |
| `check composition` | Adds one `workers.NAME` entry per worker |
| A failed `@background.listener()` | The worker shuts down as on SIGTERM, then exits with code 1. In the API, the listener restarts. |
| A failed startup | Logged with [masked secrets](16-logging.md), then exit code 3 |

Test the app with `composition.worker("runner")`.

## Run one leader

`leadership=` takes your lock as an async context manager:

```python
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi_canon import Inject, Lost


@asynccontextmanager
async def scheduler_lock(locks: Inject[Locks]) -> AsyncIterator[Lost]:
    async with locks.hold("scheduler") as lock:
        yield lock.wait_until_lost
```

Groups run inside the context. When the yielded call returns or raises, they stop and the
worker enters it again.

## Declare a handler

| Decorator | Runs | Dishka scope |
| --- | --- | --- |
| `@background.every(seconds=15)` | Now, then 15 seconds after each pass | REQUEST per pass |
| `@background.listener()` | Once per start, until it returns | APP |
| `@background.on(UserCreated)` | For each event of the group's source | REQUEST per event |
| `@background.consume(source)` | For each claimed item | REQUEST per item |

Listeners use [`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams) and `.open()` per transaction.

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
jobs = Background(settings=AgentRunSettings)


@jobs.consume(
    claim_run,
    concurrency=jobs.settings.max_concurrent_runs,
    poll_seconds=jobs.settings.queue_poll_seconds,
)
async def execute(run: ClaimedRun, execution: Inject[RunExecution]) -> None:
    await execution.execute(run)


@jobs.every(seconds=jobs.settings.refresh_seconds)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()


runner = Worker("runner", background=[jobs], grace_seconds=jobs.settings.drain_seconds)
```

| Option | Source |
| --- | --- |
| Field | Provide the settings type in APP scope. Canon reads referenced fields at startup. |
| Computed value | Use a synchronous callable with injected settings. |

```python
def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None


@background.every(seconds=refresh_interval)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()
```

`None` turns the handler off.

## Failures and shutdown

Failed passes and items are logged with a [`job_id`](16-logging.md#correlate-background-jobs)
and the loop continues. A failed listener restarts in the API and
[stops a worker](#declare-workers).

Shutdown logs name unfinished jobs after five seconds by default.

```python
app = composition.build(FastAPI(), grace_seconds=10)
test_app = composition.build(
    FastAPI(), background=False
)  # Skip jobs and their dependency checks.
```

Let `CancelledError` propagate.

### Threads and subprocesses

Cancellation cannot stop a thread; the process waits for it. Run blocking work in a
subprocess:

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

Every replica runs its groups, as does each process of `uvicorn --workers N`. Use atomic
claims in the database or [one leader](#run-one-leader).

---

Previous: [12. MCP](12-mcp.md) · [Docs](README.md) · Next: [14. Testing](14-testing.md)
