# 13. Background

**0.40.0 (unreleased).** Register background handlers alongside a feature's routes.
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

Use `Inject[T]` for services. Background handlers have no HTTP request or
authenticated identity. Pass business IDs and keep
[database transactions short](09-database.md#short-scopes-for-workers-and-streams).

## Consume an outbox

An HTTP request or WebSocket RPC can save a user and record `UserCreated`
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
Concurrency defaults to one per consumer. Configure `concurrency`,
`poll_seconds` and `wakeup` on `Background(source=...)` for typed events
or on `.consume()` for an individual queue.

## Failures and shutdown

Periodic and consumer errors are logged and their loops continue. An
embedded listener restarts after one second on failure. In a separate
process a failed listener cancels its siblings and raises so a supervisor
can restart the process.

**Unreleased.** All background groups started together share one shutdown
deadline. The default is five seconds. To change it for the FastAPI app,
pass `BackgroundOptions` when building the app.

```python
from fastapi_canon import BackgroundOptions

app = composition.build(FastAPI(), background=BackgroundOptions(grace_seconds=10))
```

In a separate process, use `await composition.run_background(grace_seconds=10)`.
Set `grace_seconds=0` for immediate cancellation.

When the FastAPI lifespan exits or you cancel the runner, Canon stops polling
and cancels listeners and pending claims. Current periodic passes and claimed
deliveries can finish, including scope cleanup and acknowledgement. At the
deadline Canon cancels remaining work and waits for cleanup before closing
services. Let `CancelledError` propagate. Allow extra time for cleanup and
HTTP shutdown. For process crashes, use recoverable claims in your source.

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

Previous: [12. MCP](12-mcp.md) · [Learning path](README.md) · Next: [20. Routers](20-routers.md)
