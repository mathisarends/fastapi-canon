# Message streams

A message stream keeps sending typed JSON messages until it ends or the client
cancels it. Each open starts its own generator. For binary data, use a
[binary stream](04-streams.md).

```python
from collections.abc import AsyncIterator

from fastapi_canon import APIRouter, WebSocketChannel
from pydantic import BaseModel


class Progress(BaseModel):
    percent: int


jobs = WebSocketChannel(namespace="jobs")


@jobs.stream()
async def progress(job_id: str) -> AsyncIterator[Progress]:
    yield Progress(percent=0)
    yield Progress(percent=100)


router = APIRouter()
router.include_channel(jobs, path="/rpc")
```

Annotate the message type. `Any` is rejected. Streams support `Inject[T]`,
`raises=`, `requires=` and middleware like methods do.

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

The generator's `finally` block runs on cancellation and disconnect. Cancelling a
stream does not cancel a job that your application runs elsewhere.
`Limits.max_streams` allows 100 active streams per connection by default.

## Resilience and slow consumers

With `reconnect` enabled, a dropped stream reopens with the same parameters. It
starts from the beginning of your generator and can miss updates. Refresh a
snapshot after a reconnect, or accept a cursor as a parameter.

A client that reads too slowly gets an error instead of silently losing messages.

To upgrade from `subscription()`, follow the
[0.15.0 migration](../../24-upgrading.md#upgrade-to-0150).

[Back to documentation](../../04-websockets.md)
