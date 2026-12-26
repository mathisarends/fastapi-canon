# TypeScript and Python clients

[Generate an SDK with SSE](02-codegen.md) and import from its package root.
Use the same methods in an [SDK with several transports](../06-codegen.md).

## Iterate over events

A discriminated union gets an enum named after the union and its tag. `RunEvent`
with the tag `type` becomes `RunEventType`.

```typescript
import { createClient, RunEventType } from "@example/runs";

const client = createClient({
  baseUrl: "http://localhost:8000",
  headers: { Authorization: "Bearer demo-token" },
});
const controller = new AbortController();
for await (const event of client.streamRunEvents(
  { runId: "demo" }, { signal: controller.signal },
)) {
  switch (event.type) {
    case RunEventType.TOKEN_DELTA: console.log(event.text); break;
    case RunEventType.RUN_COMPLETED: console.log(event.runId); break;
  }
}
```

```python
from myapp.generated import ApiClient, RunEventType

async with ApiClient(
    "http://localhost:8000", headers={"Authorization": "Bearer demo-token"}
) as client:
    async for event in client.stream_run_events(run_id="demo"):
        match event.type:
            case RunEventType.TOKEN_DELTA:
                print(event.text, end="", flush=True)
            case RunEventType.RUN_COMPLETED:
                print(event.run_id)
```

| | TypeScript | Python |
| --- | --- | --- |
| Parameters and model fields | camelCase | snake_case |
| POST body | `streamPrompt({ runId, body: { prompt: "Hello" } })` | `stream_prompt(run_id="demo", body=RunRequest(prompt="Hello"))` |
| Omit an optional parameter | Omit the key | `None` |
| Validation of parameters and events | Static types only | Pydantic |

## Cancel and clean up

In TypeScript, leaving the `for await` loop or aborting the signal cancels the
request. In Python, cancelling the task closes the response. Use `aclosing` when
you leave a loop early:

```python
from contextlib import aclosing

async with aclosing(client.stream_run_events(run_id="demo")) as events:
    async for event in events:
        print(event)
        break
```

To close the SDK, call `await client.close()` in TypeScript or
`await client.aclose()` in Python. Use `async with` to close it on exit.

## Python HTTP library

Python uses HTTPX2 by default. For HTTPX, set `python-http-client = "httpx"`.
Inject a client from the same library:

```python
import httpx2
from myapp.generated import ApiClient

async with httpx2.AsyncClient(timeout=30) as http:
    async with ApiClient("http://localhost:8000", http_client=http) as client:
        async for event in client.stream_run_events(run_id="demo"):
            print(event)
```

You close an injected client yourself.

| Timeout | Setting |
| --- | --- |
| Default client | 10 seconds to connect. Reads are unlimited so that quiet event streams stay open. |
| Injected client | Its own timeout |
| Client override | `ApiClient(url, timeout_seconds=seconds)` |
| One request | `RequestOptions(timeout_seconds=seconds)`, or `None` to disable it |

In TypeScript, see [timeouts](../26-typescript-client.md#timeouts).

<a id="http-error-contracts"></a>

## Handle errors

| Error | Meaning |
| --- | --- |
| `ProblemError` | A Canon problem, before or during the event stream. Read `.problem`. |
| `HttpError` | Another HTTP error, for example from a proxy. Has the status, response and details. |
| `ProtocolError` | The answer is malformed, for example the wrong media type. |
| `EventStreamParseError` | A `ProtocolError` for an event that is not valid JSON or does not match its model. |
| `TransportError` | The network failed, or the event stream ended without `canon.complete`. |
| `HttpTimeoutError` (TypeScript) | A `TransportError` for an exceeded open or idle limit |
| `ApiError` | Base of all errors above. |
| Pydantic `ValidationError` (Python) | You passed invalid arguments. Raised by the method call. |

Requests start with the iteration, so catch HTTP errors around the **loop**. In
Python, narrow a known problem with
`isinstance(error.problem, RequestValidationProblem)`.

Handle application events such as `RUN_FAILED` in the loop.

### Log parse errors safely

Python's `EventStreamParseError` has these fields:

| Field | Meaning |
| --- | --- |
| `operation_id` | OpenAPI operation ID |
| `category` | `invalid_json` or `invalid_event_schema` |
| `validation_errors` | Pydantic errors with `type`, `loc` and `msg`, without input values |
| `data` | The original payload |

```python
try:
    async for event in client.stream_run_events(run_id="run_abc"):
        handle(event)
except EventStreamParseError as error:
    record_failure(error.operation_id, error.category, error.validation_errors)
```

`data` and the chained exception can contain sensitive values. Do not log them.

### Read other error bodies

`HttpError.details` is not validated, because a proxy can return anything. Check
the status, then validate the body against the generated `<Operation>ErrorBody`
type:

```typescript
import { isHttpError, type StreamRunEventsErrorBody } from "@example/runs";

function decodeValidationError(
  error: unknown,
  isBody: (value: unknown) => value is StreamRunEventsErrorBody,
): StreamRunEventsErrorBody | undefined {
  if (isHttpError(error, isBody) && error.status === 422) return error.details;
  return undefined;
}
```

```python
from pydantic import TypeAdapter, ValidationError
from myapp.generated import HttpError, StreamRunEventsErrorBody

error_body = TypeAdapter(StreamRunEventsErrorBody)


def decode_validation_error(error: HttpError) -> StreamRunEventsErrorBody | None:
    if error.status != 422:
        return None
    try:
        return error_body.validate_python(error.details)
    except ValidationError:
        return None
```

Your TypeScript guard must check every field. A type assertion checks nothing.

See the complete [TypeScript](../../examples/sse/agent_runs/errors.ts) and
[Python](../../examples/sse/agent_runs/errors.py) examples.

## Python model fields

Omitted optional fields are `None`. Use `model_fields_set` to tell an omitted
field from an explicit null. Requests leave out unset fields.

Models with `additionalProperties: false` reject unknown fields. Declared extra
fields are kept and validated.

[Back to streaming](../03-streaming.md)
