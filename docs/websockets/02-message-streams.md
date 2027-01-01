# Message streams

Send typed JSON messages until the stream ends or the client cancels it.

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

Enable [reconnect](08-clients.md#reconnect). For replaceable state, pass
`on_reopen` or `onReopen` to restart the generator and refresh a snapshot:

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

### Resume a recorded log

Use the [same replay rules as SSE](../03-streaming.md#resume-a-recorded-log).
Each subscription tracks its own cursor. Choose either resume or snapshot recovery.
Without either, a disconnect ends iteration with a transport error.

```python
from fastapi_canon import Inject, Resumable, Resume


@jobs.ws.stream(raises=[cursor_expired])
async def log(
    job_id: str, resume: Inject[Resume], logs: Inject[Logs]
) -> AsyncIterator[Resumable[LogEntry]]:
    async for entry in logs.follow(job_id, after=resume.after):
        yield Resumable(entry.data, cursor=entry.position)


async with client.jobs.log(job_id="report", resume=True) as entries:
    async for entry in entries:
        print(entry.text)
```

```ts
await using entries = await client.jobs.log({ jobId }, { resume: true });
for await (const entry of entries) console.log(entry.text);
```

| Situation | Behavior |
| --- | --- |
| Reconnect | Reopen with `x-canon-after` in the named parameters, using the last yielded message's `cursor`. |
| Snapshot | Start from its position with `resume=snapshot.cursor` or `{ resume: snapshot.cursor }`. |
| Overflow | Losing a cursor-bearing message raises `stream_overflow` even with `drop_oldest`. |

## Lifecycle and wire contract

| Step | Message |
| --- | --- |
| Open | Call `jobs.progress.open`, which returns `{streamId}` |
| Data | Stream message `jobs.progress` with `{streamId, payload}` |
| End | `{streamId, complete: true}` or `{streamId, complete: false, error}` |
| Stop early | Call `jobs.progress.cancel` with `{streamId}` |

[Back to documentation](../04-websockets.md)
