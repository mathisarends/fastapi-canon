# 3. Streaming

Send typed events over HTTP with SSE.

## A typed event stream

```python
from collections.abc import AsyncIterator

from fastapi.sse import EventSourceResponse
from pydantic import BaseModel

from fastapi_canon import Inject, Router, gate

router = Router(namespace="runs", prefix="/runs")


class RunEvent(BaseModel):
    run_id: str
    message: str


@gate(raises=[run_not_found])
async def open_run(run_id: str, runs: Inject[RunService]) -> Run:
    return await runs.get(run_id)


@router.get("/{run_id}/events", response_class=EventSourceResponse, requires=open_run)
async def events(run: Inject[Run]) -> AsyncIterator[RunEvent]:
    yield RunEvent(run_id=run.id, message="Started")
    yield RunEvent(run_id=run.id, message="Completed")
```

Every stream ends with `canon.complete` or `canon.problem`, so clients can tell "done" from
"connection dropped".

For event IDs or names, annotate `AsyncIterator[RunEvent | ServerSentEvent]` and yield
`ServerSentEvent(data=event, id=event.run_id)` from `fastapi.sse`.

## Read IDs and event names in generated clients

```python
from typing import Annotated

from pydantic import Field

from fastapi_canon import Event

type RunUpdate = Annotated[TokenDelta | RunFailed, Field(discriminator="type")]


@router.get("/{run_id}/updates", response_class=EventSourceResponse, requires=open_run)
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
@router.get("/{run_id}/log", response_class=EventSourceResponse)
async def log(run_id: str, runs: Inject[Runs]) -> AsyncIterator[RunEvent | RunFailed]:
    try:
        async for event in runs.follow(run_id):
            yield event
    except RunError as error:
        yield RunFailed(reason=error.reason)
```

## POST event streams

```python
@router.post("/chat", response_class=EventSourceResponse, raises=[quota_exceeded])
async def chat(prompt: Prompt) -> AsyncIterator[Token]:
    async for text in model.stream(prompt.text):
        yield Token(text=text)
```

## Event unions

```python
RunEvent = Annotated[TokenDelta | ToolCall | RunCompleted, Field(discriminator="type")]
```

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
[generation options](sse/02-codegen.md) ·
[SSE endpoints outside Canon](sse/03-native-transports.md) ·
[runnable example](../examples/streams/README.md)

---

Previous: [2. Errors](02-errors.md) · [Docs](README.md) · Next: [4. WebSockets](04-websockets.md)
