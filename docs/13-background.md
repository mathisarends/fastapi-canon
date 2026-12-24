# 13. Background

Register background handlers alongside a feature's routes.
They start when FastAPI enters its lifespan and stop before services close.

```python
from fastapi import FastAPI

from fastapi_canon import Background, Composition, Feature

background = Background()


@background.every(seconds=15)
async def reconcile() -> None:
    print("Checking inventory")


feature = Feature(name="inventory", background=[background])
composition = Composition(features=[feature])
app = composition.build(FastAPI())
```

For a separate process, pass `background=False` to `build()` in the API
and run `await composition.run_background()` in the other process. It uses
the same providers without starting FastAPI, feature lifespans or startup
migration checks. Building and checking validate dependencies without
running handlers.

| Decorator | Execution | Dishka scope |
| --- | --- | --- |
| `@background.on(UserCreated)` | When the group's source delivers this event type | Fresh REQUEST per event |
| `@background.task()` | One call per start, for example a listener | APP |
| `@background.every(seconds=15)` | Immediately, then 15 seconds after each pass ends | Fresh REQUEST per pass |
| `@background.consume(source)` | One call per claimed item | Fresh REQUEST per item |

Use `Inject[T]` for services. In a long-running listener, inject
[`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams)
to finish each transaction before waiting for the next item. Background handlers
have no HTTP request or authenticated identity. Pass business IDs in the job.

## Consume an outbox

An HTTP request or WebSocket call can save a user and record `UserCreated`
[in one transaction](09-database.md#transactional-outbox). The application
supplies a source that reads committed events.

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

Register the group with `Feature(background=[background])`. One source feeds
all `.on()` handlers in the group. Canon matches the exact event class and
runs matching handlers in registration order in one REQUEST scope. The first
failure stops dispatch. Unknown types, handler errors and scope cleanup
failures reach the source as exceptions.

Acknowledge only on successful exit from `claim()`. Your application owns
retries and deduplication. Retrying an event repeats earlier handlers too.
Use separate durable deliveries for independently retried effects.

Run the [welcome email example](../examples/background/README.md) with
`uv run --frozen python -m examples.background.app`. It uses a local mailbox.

## Consume an existing queue

A reservation table can already be the queue. This example adapts a browser
scheduler that owns the reservation, retry and recovery policy.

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

Canon serializes claims while capacity remains. With `key=`, the first
argument is the set of locally busy keys. Otherwise the source takes only
injected services. An async function returns an item or `None`. An async
generator can yield once and handle completion or failure after the handler's
scope closes.

A failed item doesn't delay the next claim. The source decides when that item
becomes available again, for example with a `retry_at` column. A failed claim
is retried after `poll_seconds` or a wakeup.

Sources use APP services. Provide each `asyncio.Event` subclass at APP scope
and inject it where work arrives to call `set()`. Give each loop its own
subclass. A signal during a pass requests another one.

| Option | Default | Effect |
| --- | --- | --- |
| `concurrency` | 1 | Items handled at the same time |
| `poll_seconds` | 1 | Longest wait on an empty queue |
| `wakeup` | None | Event subclass that ends the wait early |

Set them on `Background(source=...)` for typed events or on `.consume()` for one
queue.

## Read options from settings

Pass a function to `seconds`, `poll_seconds` or `concurrency` to read the value
from an APP service.

```python
def refresh_interval(settings: Inject[SyncSettings]) -> float | None:
    return settings.refresh_seconds or None


@background.every(seconds=refresh_interval)
async def refresh(catalog: Inject[Catalog]) -> None:
    await catalog.refresh()
```

Canon calls the function once at start and validates the result like a literal.
Return `None` to leave that handler off. The others in the group still start.

## Failures and shutdown

Periodic and consumer errors are logged with a
[`job_id`](10-observability.md#correlate-background-jobs) and their loops
continue. An embedded listener restarts after one second on failure. In a
separate process a failed listener cancels its siblings and raises so a
supervisor can restart the process.

All background groups started together share one shutdown
deadline. The default is five seconds. To change it for the FastAPI app,
pass `BackgroundOptions` when building the app.

```python
from fastapi_canon import BackgroundOptions

app = composition.build(FastAPI(), background=BackgroundOptions(grace_seconds=10))
```

In a separate process, use `await composition.run_background(grace_seconds=10)`.
Set `grace_seconds=0` for immediate cancellation.

On shutdown, Canon:

1. Stops polling and cancels listeners and pending claims.
2. Lets running passes and claimed deliveries finish until the deadline.
3. Cancels the remaining work, waits for its cleanup and closes services.

Let `CancelledError` propagate, and allow extra time for cleanup and HTTP
shutdown. Make claims recoverable in your source to survive a process crash.

### Threads and subprocesses

Cancellation cannot stop a thread. Work in `asyncio.to_thread` keeps running
after the deadline. Run blocking work in a subprocess and terminate it when the
handler is cancelled.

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

Acknowledge the claim only after the process succeeded, so another worker can
take over an interrupted job.

## Scale across processes

Every replica starts its registered handlers by default. For a single scheduler, keep the
election in your infrastructure. After acquiring leadership, reconcile
committed reservations before starting the group. In the browser example,
run this **inside the existing election loop** with an APP container.

```python
await repository.reconcile(provisioner.slots())
async with asyncio.TaskGroup() as group:
    group.create_task(watch_leadership(connection))
    group.create_task(scheduler.run(container, grace_seconds=0))
```

Have the watcher raise on leadership loss to cancel the group immediately.
Keep ownership checks in the repository. Leave this group out of automatic startup.
For independent consumers across replicas, use atomic database claims.

---

Previous: [12. MCP](12-mcp.md) · [Learning path](README.md) · Next: [14. Testing](14-testing.md)
