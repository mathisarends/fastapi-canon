# 3. Streaming

Send typed events over HTTP with SSE.

## A typed event stream

```python
from collections.abc import AsyncIterator

from pydantic import BaseModel

from fastapi_canon import Inject, Router, gate

router = Router(namespace="runs", prefix="/runs")


class RunEvent(BaseModel):
    run_id: str
    message: str


@gate(raises=[run_not_found])
async def open_run(run_id: str, runs: Inject[RunService]) -> Run:
    return await runs.get(run_id)


@router.sse.get("/{run_id}/events", requires=open_run)
async def events(run: Inject[Run]) -> AsyncIterator[RunEvent]:
    yield RunEvent(run_id=run.id, message="Started")
    yield RunEvent(run_id=run.id, message="Completed")
```

Every stream ends with `canon.complete` or `canon.problem`, so clients can tell "done" from
"connection dropped".

## Read IDs and event names in generated clients

```python
from typing import Annotated

from pydantic import Field

from fastapi_canon import Event

type RunUpdate = Annotated[TokenDelta | RunFailed, Field(discriminator="type")]


@router.sse.get("/{run_id}/updates", requires=open_run)
async def updates(run: Inject[Run]) -> AsyncIterator[Event[RunUpdate]]:
    async for item in run.follow():
        yield Event(data=item.payload, event=item.payload.type, id=item.position)
```

```python
async for frame in client.runs.updates(run_id=run_id):
    if isinstance(frame.data, TokenDelta):
        print(frame.data.text)
    if frame.id is not None:
        save_position(frame.id)
```

```ts
for await (const frame of client.runs.updates({ runId })) {
  if (frame.data.type === "token.delta") console.log(frame.data.text);
  if (frame.id != null) savePosition(frame.id);
}
```

| Frame | Meaning |
| --- | --- |
| No `id:` | `None` or `undefined`. Keep the saved cursor. |
| Empty `id:` | `""`. Clear the saved cursor. |
| `event: run.failed` | Business data. Only `canon.*` names are reserved. |

With `type Frame[T] = Event[T]`, use `AsyncIterator[Frame[RunUpdate]]` for the same stream.

`AsyncIterator[T]` keeps payload-only clients. Clients neither reconnect nor replay events.

## Resume a recorded log

Use GET for reads. Start work separately. Replay entries after the supplied cursor,
then follow live entries without a gap. Use a stable starting point when `after` is
`None`. Your application owns ordering, retention and expired cursors.

```python
from fastapi_canon import Resumable, Resume


@router.sse.get("/{run_id}/log", raises=[cursor_expired])
async def log(
    run_id: str, resume: Inject[Resume], runs: Inject[Runs]
) -> AsyncIterator[Resumable[RunEvent]]:
    async for entry in runs.follow(run_id, after=resume.after):
        yield Resumable(entry.event, cursor=entry.position)


async for entry in client.runs.log(run_id="demo", resume=True):
    print(entry.message)
```

```ts
for await (const entry of client.runs.log({ runId }, { resume: true })) {
  console.log(entry.message);
}
```

| Situation | Behavior |
| --- | --- |
| Cursor | Use a stable, nonempty string of visible ASCII characters without spaces. |
| Disconnect | Retry GET up to three consecutive times with the last yielded `id` as `Last-Event-ID`. |
| Buffered events | The same iterator delivers buffered entries or reads them again. Duplicates are possible. |
| Processing | Yielding an event does not confirm your application saved it. Make processing idempotent. |
| Completion, cancellation or problem | Stop. For `cursor_expired`, reload a snapshot and pass its cursor as `resume`. |
| Resume omitted | A dropped stream raises `TransportError`. |

See [WebSocket recovery](websockets/02-message-streams.md#resilience-and-slow-consumers).

## Check before you stream

The generator runs **after** the response has started. Put checks in a
[gate](15-authentication.md), like `open_run` above.

| Fails in | Client sees |
| --- | --- |
| a gate or dependency | HTTP problem response (401, 404, …) |
| the generator | `canon.problem` event, then the event stream ends |
| the network | a transport error |

Declare public generator failures in `raises=`. Others send `internal_error`.

## Report a failed job

Send a failure of the job itself as your own event. Catch only that exception:

```python
@router.sse.get("/{run_id}/report")
async def report(
    run_id: str, runs: Inject[Runs]
) -> AsyncIterator[RunEvent | RunFailed]:
    try:
        async for event in runs.follow(run_id):
            yield event
    except RunError as error:
        yield RunFailed(reason=error.reason)
```

## POST event streams

```python
@router.sse.post("/chat", raises=[quota_exceeded])
async def chat(prompt: Prompt) -> AsyncIterator[Token]:
    async for text in model.stream(prompt.text):
        yield Token(text=text)
```

For one handler serving both methods, use
`@router.sse.api_route("/events", methods=["GET", "POST"])`.

## Services in long event streams

Request-scoped services close before streaming. Use
[`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams) and call `.open()` inside the stream.

## Describe an existing raw SSE response

```python
from fastapi.responses import StreamingResponse
from fastapi_canon import CanonResponse, ResponseHeaders

headers: ResponseHeaders = ("Cache-Control",)


@router.get("/feed", response=CanonResponse.sse(headers=headers))
async def feed() -> StreamingResponse:
    return StreamingResponse(
        frames(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )
```

## Use it from a client

The operation ID `runs.events` becomes `client.runs.events`:

```python
from myapp.generated import ApiClient

async with ApiClient("http://localhost:8000") as client:
    async for event in client.runs.events(run_id="demo"):
        print(event.message)
```

More: [clients](sse/01-clients.md) ·
[generation options](sse/02-codegen.md)

---

Previous: [2. Errors](02-errors.md) · [Docs](README.md) · Next: [4. WebSockets](04-websockets.md)
