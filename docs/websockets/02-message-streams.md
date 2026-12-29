# Message streams

Send typed JSON messages until the stream ends or the client cancels it.

```python
from collections.abc import AsyncIterator

from fastapi_canon import Feature, Router, public
from pydantic import BaseModel


class Progress(BaseModel):
    percent: int


jobs = Router(namespace="jobs", requires=public)


@jobs.ws.stream()
async def progress(job_id: str) -> AsyncIterator[Progress]:
    yield Progress(percent=0)
    yield Progress(percent=100)


feature = Feature(name="jobs", routers=[jobs])
```

Python:

```python
async with client.jobs.progress(job_id="report") as updates:
    async for update in updates:
        print(update.percent)
```

TypeScript:

```typescript
await using updates = await client.jobs.progress({ jobId: "report" });
for await (const update of updates) {
  console.log(update.percent);
}
```

Leaving the block cancels the message stream. Each open starts its own generator.

## Database work in a stream

A stream keeps its REQUEST scope until it ends. Commit before generating tokens
(`canon.database.W001`).

```python
@session.ws.stream()
async def run(
    prompt: str, saves: Inject[Scoped[SaveMessage]], model: Inject[Model]
) -> AsyncIterator[Token]:
    async with saves.open() as save:
        await save(prompt)
    async for token in model.generate(prompt):
        yield token
```

## Name a union of messages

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

## Clean up

`finally` runs on cancellation and disconnect. Wrap a generator you iterate in `aclosing`:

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

`Limits(max_streams=...)` allows 100 active streams per connection by default.

## Resilience and slow consumers

With `reconnect`, a dropped stream reopens from the start of your generator and can miss updates.
Load a snapshot after each open:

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

A full queue raises `WebSocketTransportError` with code `stream_overflow`. For replaceable
updates, drop old ones:

```python
options = WebSocketOptions(stream_queue_size=20, stream_overflow="drop_oldest")
```

```typescript
const websocket = { streamQueueSize: 20, streamOverflow: "drop_oldest" };
```

## Lifecycle and wire contract

| Step | Message |
| --- | --- |
| Open | Call `jobs.progress.open`, which returns `{streamId}` |
| Data | Stream message `jobs.progress` with `{streamId, payload}` |
| End | `{streamId, complete: true}` or `{streamId, complete: false, error}` |
| Stop early | Call `jobs.progress.cancel` with `{streamId}` |

[Back to documentation](../04-websockets.md)
