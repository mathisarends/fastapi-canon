# Message streams

A message stream keeps sending typed JSON messages until it ends or the client
cancels it. Each open starts its own generator. Read the declarations from
`namespace.streams`. For bytes or binary input and output ports, use
[`@router.stream(path)`](04-streams.md).

```python
from collections.abc import AsyncIterator

from fastapi_canon import Feature, WebSocket, WebSocketNamespace
from pydantic import BaseModel


class Progress(BaseModel):
    percent: int


jobs = WebSocketNamespace("jobs")


@jobs.stream()
async def progress(job_id: str) -> AsyncIterator[Progress]:
    yield Progress(percent=0)
    yield Progress(percent=100)


socket = WebSocket("/ws", namespaces=[jobs])
feature = Feature(name="jobs", sockets=[socket])
```

Annotate the message type. `Any` is rejected. Streams support `Inject[T]`,
`raises=`, `requires=` and middleware like methods do.

## Database work in a stream

A stream keeps its REQUEST scope until it ends. A service that holds the database
session would keep one transaction and connection open that long. Canon warns with
`canon.database.W001`. Inject `Scoped[T]` to commit each unit of work:

```python
@session.stream()
async def run(
    prompt: str, save: Inject[Scoped[SaveMessage]], model: Inject[Model]
) -> AsyncIterator[Token]:
    await save(prompt)
    async for token in model.generate(prompt):
        yield token
```

See [short scopes](../../09-database.md#short-scopes-for-workers-and-streams).
## Name a union of messages

Declare the union with `type`. The contract and the generated clients export it
under that name.

```python
class Finished(BaseModel):
    result: str


type JobEvent = Progress | Finished


@jobs.stream()
async def events(job_id: str) -> AsyncIterator[JobEvent]:
    yield Progress(percent=100)
    yield Finished(result="report.pdf")
```

```typescript
import type { JobEvent } from "./generated";
```

## Generated Python

Open a stream as a context manager:

```python
async with client.jobs.progress(job_id="report") as updates:
    async for update in updates:
        print(update.percent)
```

Leaving the block cancels the stream and waits for its cleanup. Each stream has one
consumer. To share updates across views, open it once and distribute the results
in your application.

## Generated TypeScript

```typescript
await using updates = await client.jobs.progress({ job_id: "report" });
for await (const update of updates) {
  console.log(update.percent);
}
```

Leaving the loop or the scope cancels the stream. You can also call `close()`.

## Lifecycle and wire contract

For the stream `jobs.progress`:

| Step | Message |
| --- | --- |
| Open | Call `jobs.progress.open`, which returns `{streamId}` |
| Data | Notification `jobs.progress` with `{streamId, payload}` |
| End | `{streamId, complete: true}` or `{streamId, complete: false, error}` |
| Stop early | Call `jobs.progress.cancel` with `{streamId}` |

The generator's `finally` block runs on cancellation and disconnect, while its
injected services are still open. Wrap a generator you iterate yourself in
`aclosing` so it closes first.

```python
from contextlib import aclosing


@jobs.stream()
async def watch(job_id: str, watchers: Inject[JobWatchers]) -> AsyncIterator[Progress]:
    await watchers.register(job_id)
    try:
        async with aclosing(watchers.updates(job_id)) as updates:
            async for update in updates:
                yield update
    finally:
        await watchers.unregister(job_id)
```

Cancelling a stream does not cancel a job that your application runs elsewhere.
`Limits.max_streams` allows 100 active streams per connection by default.

## Resilience and slow consumers

With `reconnect` enabled, a dropped stream reopens with the same parameters. It
starts from the beginning of your generator and can miss updates. Load a snapshot
after opening the stream and again in `on_reopen` or `onReopen`:

```python
async with client.jobs.progress(job_id="report", on_reopen=load_snapshot) as updates:
    await load_snapshot()
    async for update in updates:
        apply(update)
```

```typescript
await using updates = await client.jobs.progress(
  { job_id: "report" },
  { onReopen: loadSnapshot },
);
await loadSnapshot();
for await (const update of updates) apply(update);
```

The callback runs once per reopen. The stream waits for it before it delivers the
next message. Alternatively, accept a cursor as a parameter.

A client that reads too slowly gets an error instead of silently losing messages.

[Back to documentation](../../04-websockets.md)
