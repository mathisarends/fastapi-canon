# SSE client generation

[Configure a client](../06-codegen.md#configure) with `transports = ["sse"]`.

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
