# 13. Background

Run periodic tasks, listeners and consumers alongside routes.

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

These groups start and stop with the API.

## Declare workers

Each worker runs its groups in a separate process.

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

Start one command per replica. Logs identify workers by name.

| In a worker | Behavior |
| --- | --- |
| Feature routes, WebSockets, MCP, WebRTC | Not mounted |
| Providers, integrations, middleware, feature lifespans | Same as in the API |
| Worker without routers | No port, OpenAPI schema or docs |
| `routers=[probes]` | `fastapi-canon worker NAME --port 8001` serves them with Uvicorn |
| `grace_seconds=` | Seconds (default 5), [field or callable](#read-options-from-settings) |
| `check composition` | Adds one `workers.NAME` entry per worker |
| Failed listener | SIGTERM-style shutdown, then exit code 1 |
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

When the yielded call returns or raises, groups stop and the worker reenters the context.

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
scheduler = Background(settings=SchedulerSettings)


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
    concurrency=scheduler.settings.capacity,
    poll_seconds=scheduler.settings.poll_seconds,
    wakeup=Dispatch,
)
async def start(item: Reservation, provision: Inject[ProvisionBrowser]) -> None:
    await provision(item)
```

- With `key=`, the source receives in-flight keys.
- Return `None` for an empty queue.
- Provide `Dispatch` in APP scope. Call `set()` when work arrives.

| Option | Default | Effect |
| --- | --- | --- |
| `concurrency` | 1 | Maximum simultaneous items |
| `poll_seconds` | 1 | Longest wait on an empty queue |
| `wakeup` | None | Event that interrupts polling delays |

## Read options from settings

```python
jobs = Background(settings=AgentRunSettings)


@jobs.every(seconds=jobs.settings.refresh_seconds)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()


runner = Worker("runner", background=[jobs], grace_seconds=jobs.settings.drain_seconds)
```

Provide settings in APP scope. Canon reads fields at startup. For computed values,
use a synchronous callable:

```python
def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None


@background.every(seconds=refresh_interval)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()
```

`None` turns the handler off.

## Failures and shutdown

Loops log failures with a [`job_id`](16-logging.md#correlate-background-jobs) and continue.
Failed listeners restart in the API and [stop workers](#declare-workers).

```python
from fastapi_canon import Shutdown


@background.listener()
async def listen(queue: Inject[RunQueue], shutdown: Inject[Shutdown]) -> None:
    while not shutdown.requested:
        await queue.process_next()
```

| Handler | Shutdown |
| --- | --- |
| Listener with `Inject[Shutdown]` | Finish the current item or use `await shutdown.wait()`. |
| Other listener | Cancel immediately. |
| Periodic task, consumer or event handler | Finish current work. Inject the same signal when needed. |
| Grace expires | Log and cancel unfinished jobs. Zero cancels immediately. |
| Leadership changes | Signal outgoing jobs. Each new term gets a fresh signal. |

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
