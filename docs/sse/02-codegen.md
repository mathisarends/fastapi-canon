# SSE client generation

## Export and generate

```toml
[codegen]
version = 2
app = "myapp.main:app"

[codegen.targets.web]
transports = ["sse"]
language = "typescript"
output = "web/generated"
package-name = "@example/runs"

[codegen.targets.python]
transports = ["sse"]
language = "python"
output = "."
package = "myapp.generated"
```

```sh
uv run fastapi-canon generate                  # export the contract and write every client
uv run fastapi-canon generate --check --diff   # check in CI without writing
```

| Client | Needs |
| --- | --- |
| TypeScript | No runtime dependencies |
| Python with HTTPX2 | Python 3.12+, `httpx2>=2.13.1,<3`, `pydantic>=2.11.2` |
| Python with HTTPX | `httpx>=0.28` instead of `httpx2` |

See [client generation](../06-codegen.md) for all options.

### Use a contract from another service

Save it as `contracts/openapi.json` next to the configuration and omit `app`.

### Method names

| Operation ID | Client member |
| --- | --- |
| `projects.events` | `client.projects.events` |
| `projects.members.updates` | `client.projects.members.updates` |
| `events`, with or without tags | `client.events` |

## Event discriminators

`OptionalDiscriminatorWarning` means the tag of an event union is optional in the schema. Mark
serialized defaults as required on your output models:

```python
from pydantic import BaseModel, ConfigDict


class StreamEvent(BaseModel):
    model_config = ConfigDict(
        json_schema_mode_override="serialization",
        json_schema_serialization_defaults_required=True,
    )
```

## Runtime validation and unknown variants

| Unknown event variant | Default | Change it with |
| --- | --- | --- |
| Python | Raises `EventStreamParseError` | `RequestOptions(unknown_events="ignore")` |
| TypeScript | Passes it to your loop | `{ unknownEvents: "ignore" }` |

```python
from myapp.generated import RequestOptions

options = RequestOptions(unknown_events="ignore")
async for event in client.stream_run_events(run_id="run_abc", options=options):
    ...
```

```typescript
for await (const event of client.streamRunEvents(
  { runId: "run_abc" }, { unknownEvents: "ignore" },
)) {
  handle(event);
}
```

`ignore` skips only objects with an unknown string tag.

## Validation support matrix

| Boundary | Python | TypeScript |
| --- | --- | --- |
| Parameters and request body | Validated by the call | Static types |
| SSE events | Validated during iteration | Static types |
| HTTP error bodies | [Validate them yourself](01-clients.md#read-other-error-bodies) | [Validate them yourself](01-clients.md#read-other-error-bodies) |

The server must still validate every request.

## Source diagnostics and CI policy

With `strict`, generation fails on constraints that the client cannot enforce:

```toml
[codegen.targets.python]
transports = ["sse"]
language = "python"
output = "sdk"
package = "generated"
strict = true
diagnostics = "reports/python.json"
allow-diagnostics = "reviewed-python.json"
```

Accept a reviewed one by copying its ID from the report:

```json
{
  "allow": [
    {
      "id": "unsupported-constraint:<copy the exact ID from the report>",
      "reason": "The server enforces the array length."
    }
  ]
}
```

A changed constraint gets a new ID. Stale entries fail.

[Back to streaming](../03-streaming.md)
