# Message streams

A message stream keeps sending typed JSON messages until it ends or the client
cancels it. Each open starts its own generator. For bytes or binary input and
output ports, use [`@router.stream(path)`](04-binary-streams.md).

```python
from collections.abc import AsyncIterator

from fastapi_canon import Feature, Router
from pydantic import BaseModel


class Progress(BaseModel):
    percent: int


jobs = Router(namespace="jobs")


@jobs.ws.stream()
async def progress(job_id: str) -> AsyncIterator[Progress]:
    yield Progress(percent=0)
    yield Progress(percent=100)


feature = Feature(name="jobs", routers=[jobs])
```

Annotate the message type. `Any` is rejected. Message streams support `Inject[T]`,
`raises=`, `requires=` and middleware like methods do.

## Database work in a stream

A message stream keeps its REQUEST scope until it ends. A service that holds the database
session would keep one transaction and connection open that long. Canon warns with
`canon.database.W001`. Inject `Scoped[T]` to commit each unit of work:

```python
@session.ws.stream()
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


@jobs.ws.stream()
async def events(job_id: str) -> AsyncIterator[JobEvent]:
    yield Progress(percent=100)
    yield Finished(result="report.pdf")
```

```typescript
import type { JobEvent } from "./generated";
```

## Generated Python

Open a message stream as a context manager:

```python
async with client.jobs.progress(job_id="report") as updates:
    async for update in updates:
        print(update.percent)
```

Leaving the block cancels the message stream and waits for its cleanup. Each has one
consumer. To share updates across views, open it once and distribute the results
in your application.

## Generated TypeScript

```typescript
await using updates = await client.jobs.progress({ jobId: "report" });
for await (const update of updates) {
  console.log(update.percent);
}
```

Leaving the loop or the scope cancels the message stream. You can also call `close()`.

## Lifecycle and wire contract

For the message stream `jobs.progress`:

| Step | Message |
| --- | --- |
| Open | Call `jobs.progress.open`, which returns `{streamId}` |
| Data | Stream message `jobs.progress` with `{streamId, payload}` |
| End | `{streamId, complete: true}` or `{streamId, complete: false, error}` |
| Stop early | Call `jobs.progress.cancel` with `{streamId}` |

The generator's `finally` block runs on cancellation and disconnect, while its
injected services are still open. Wrap a generator you iterate yourself in
`aclosing` so it closes first.

```python
from contextlib import aclosing


@jobs.ws.stream()
async def watch(job_id: str, watchers: Inject[JobWatchers]) -> AsyncIterator[Progress]:
    await watchers.register(job_id)
    try:
        async with aclosing(watchers.updates(job_id)) as updates:
            async for update in updates:
                yield update
    finally:
        await watchers.unregister(job_id)
```

Cancelling a message stream does not cancel a job that your application runs elsewhere.
`Limits.max_streams` allows 100 active message streams per connection by default.

## Resilience and slow consumers

With `reconnect` enabled, a dropped message stream reopens with the same parameters. It
starts from the beginning of your generator and can miss updates. Load a snapshot
after opening it and again in `on_reopen` or `onReopen`:

```python
async with client.jobs.progress(job_id="report", on_reopen=load_snapshot) as updates:
    await load_snapshot()
    async for update in updates:
        apply(update)
```

```typescript
await using updates = await client.jobs.progress(
  { jobId: "report" },
  { onReopen: loadSnapshot },
);
await loadSnapshot();
for await (const update of updates) apply(update);
```

The callback runs once per reopen. The message stream waits for it before it delivers the
next message. Alternatively, accept a cursor as a parameter.

You can open the same method several times. Each stream has its own queue.
Read updates as they arrive. Set `stream_queue_size` or `streamQueueSize`
to bound pending messages, regardless of the total length of a stream.

By default, a full queue raises `WebSocketTransportError` with code
`stream_overflow`. A full consumer queue ends that stream. A full connection
queue closes the transport.

For replaceable updates, pass `stream_overflow="drop_oldest"` in Python or
`streamOverflow: "drop_oldest"` in TypeScript. Only a queued payload can be
discarded. A queued error or completion triggers the overflow error instead.

Set the [queue options](08-clients.md#connection-options) when connecting.
The callback receives the method, drop count and source (`subscriber` or
`transport`). A transport reports no method. Read `dropped_stream_messages`
or `droppedStreamMessages` on the client for consumer drops and on a custom
transport for its queue.

[Back to documentation](../../04-websockets.md)
