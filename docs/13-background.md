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

## Run a standalone composition

```python
scheduler = Composition(
    service="scheduler",
    features=[storage],
    background=[dispatch, reaper],
    logging=logs,
)
```

```console
fastapi-canon run --composition shop.scheduler:scheduler
```

Use APP providers, lifespans, database and telemetry without FastAPI.
Allow five seconds to drain. For [leadership](#run-one-leader) or custom
grace, replace `background=` with `workers=[Worker(...)]`.

| Exit | Cause |
| --- | --- |
| 0 | Signal |
| 1 | Listener or shutdown failure |
| 2 | Invalid target |
| 3 | Startup failure |

## Declare workers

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

Use atomic claims or [leadership](#run-one-leader) across replicas and Uvicorn
processes. Logs identify workers by name.

| Worker option | Effect |
| --- | --- |
| Default | API providers, integrations and lifespans. No feature routes or port. |
| `routers=[probes]` | Serve probes with `--port 8001` |
| `grace_seconds=` | Seconds (default 5), [field or callable](#read-options-from-settings) |
| Startup failure | [Redact secrets](16-logging.md) and exit with code 3 |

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

When the yielded call returns or raises, drain jobs before reacquiring the lock.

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

Acknowledge on normal exit. Failure retries all handlers.

```console
uv run --frozen python -m examples.background.app
```

## Consume an existing queue

```python
scheduler = Background(settings=SchedulerSettings)


class Dispatch(asyncio.Event):
    pass


async def claim(
    in_flight: frozenset[UUID],
    repository: Inject[SqlSessionRequestRepository],
) -> Reservation | None:
    return await repository.claim(in_flight=in_flight)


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

## Renew a claim

```python
from fastapi_canon import Inject, Lease


async def renew_run(run: ClaimedRun, runs: Inject[AgentRuns]) -> bool:
    return await runs.renew(run.claim)


@jobs.consume(claim_run, lease=Lease(renew_run, ttl_seconds=30))
async def execute(run: ClaimedRun, execution: Inject[RunExecution]) -> None:
    async with asyncio.timeout(3600):
        await execution.execute(run)
```

| Renewal every `ttl_seconds / 3` | Effect |
| --- | --- |
| `True` | Continue, also during shutdown |
| `False` | Cancel the handler of a lost claim or stopped run |
| Exception | Retry, then cancel after `ttl_seconds` |

Use the TTL of your claim query. Save the result last, guarded by the claim.

## Read options from settings

```python
jobs = Background(settings=AgentRunSettings)


@jobs.every(seconds=jobs.settings.refresh_seconds)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()


runner = Worker("runner", background=[jobs], grace_seconds=jobs.settings.drain_seconds)
```

Provide APP settings on every replica. Canon resolves options once at startup,
before the first election.

```python
def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None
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
```

Let `CancelledError` propagate.

### Threads and subprocesses

Threads delay shutdown. Use a subprocess for blocking work.

```python
@background.consume(claim_render)
async def render(job: RenderJob) -> None:
    process = await asyncio.create_subprocess_exec("render", job.source)
    try:
        await process.wait()
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
```

---

Previous: [12. MCP](12-mcp.md) · [Docs](README.md) · Next: [14. Testing](14-testing.md)
