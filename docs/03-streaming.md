# 3. Streaming

Send a sequence of typed events over HTTP: tokens, progress, notifications.
These event streams use SSE, which is part of the base install.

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

For event IDs or custom event names, import `ServerSentEvent` from `fastapi.sse`,
annotate the generator with `AsyncIterator[RunEvent | ServerSentEvent]`, and
yield `ServerSentEvent(data=event, id=event.run_id)`.
The payload type defines the contract. Every event stream
ends with either `canon.complete` or a `canon.problem` event, so clients can
tell "done" from "connection dropped".

## The one rule: check before you stream

The generator body runs **after** the response has started. Anything that should
fail with an HTTP status (authentication, missing resources) belongs in a
[gate](05-composition.md#access-gates), like `open_run` above.

| Fails in | Client sees |
| --- | --- |
| a gate or dependency | HTTP problem response (401, 404, …) |
| the generator | `canon.problem` event, then the event stream ends |
| the network | a transport error |

Declare public generator failures in `raises=` and let Canon send the terminal
event. A registered error missing from the event stream's `raises=` sends a generic
[`internal_error`](02-errors.md#built-in-errors). Check the server log for the missing declaration.

## Report a failed job

When the event stream works but the job it reports on failed, send the failure as an
event of your own. Catch only the job's exception:

```python
@router.get("/{run_id}/log", response_class=EventSourceResponse)
async def log(run_id: str, runs: Inject[Runs]) -> AsyncIterator[RunEvent | RunFailed]:
    try:
        async for event in runs.follow(run_id):
            yield event
    except RunError as error:
        yield RunFailed(reason=error.reason)
```

Every other exception still ends the event stream with `canon.problem` and reaches the
log. Catching `Exception` here would hide your own bugs behind a normal event.

## POST event streams

Use `@router.post` when the request needs a JSON body, as most chat and agent
endpoints do:

```python
@router.post("/chat", response_class=EventSourceResponse, raises=[quota_exceeded])
async def chat(prompt: Prompt) -> AsyncIterator[Token]:
    async for text in model.stream(prompt.text):
        yield Token(text=text)
```

## Event unions

A discriminated union gives clients exhaustive, typed events:

```python
RunEvent = Annotated[TokenDelta | ToolCall | RunCompleted, Field(discriminator="type")]
```

## Services in long event streams

Request-scoped services close before the event stream starts. Use
[`Inject[Scoped[T]]`](09-database.md#short-scopes-for-workers-and-streams)
for one transaction per call. For several calls in one transaction, inject
`ServiceScope[T]` and close the scope before yielding. Both keep the verified actor on protected
event streams.

## Describe an existing raw SSE response

For a handler that already writes SSE frames, document the media type and headers
with `CanonResponse.sse()`. Set the actual headers on the response.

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

For typed event streams, use `response_class=EventSourceResponse` and omit
`response=`. The return annotation supplies the event schema.

## Use it from a client

The operation ID `runs.events` becomes `client.runs.events`:

```python
from myapp.generated import ApiClient

async with ApiClient("http://localhost:8000") as client:
    async for event in client.runs.events(run_id="demo"):
        print(event.message)
```

## Go deeper

- [Clients](integrations/sse/01-clients.md): TypeScript usage, cancellation, validation
- [Generation options](integrations/sse/02-codegen.md): naming, diagnostics, CI policy
- [Existing SSE endpoints](integrations/sse/03-native-transports.md): generate clients for SSE endpoints outside Canon
- Runnable: [authenticated GET and POST event streams](../examples/streams/README.md)

---

Previous: [2. Errors](02-errors.md) · [Learning path](README.md) · Next: [4. WebSockets](04-websockets.md)
