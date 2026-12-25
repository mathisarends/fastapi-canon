# Contracts and client generation

Install `fastapi-canon[codegen]`. Select `transports = ["sse"]` for event
streams alone. [Add other transports](../../06-codegen.md) to the same target
to share credentials and connections.

## Export and generate

Add a target for each client to `fastapi-canon.toml`:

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

Import `ApiClient` from `myapp.generated`. For TypeScript, build the generated
package and install it in your frontend.

See [client generation](../../06-codegen.md#run) for targets, offline runs and exit
codes. The generator only removes files that it wrote itself.

| Client | Needs |
| --- | --- |
| TypeScript | No runtime dependencies |
| Python with HTTPX | Python 3.12+, `httpx>=0.28`, `pydantic>=2.11.2` |
| Python with HTTPX2 | `httpx2>=2.13.1,<3` instead of `httpx` |

### Use a contract from another service

Save the document as `contracts/openapi.json` next to the configuration and omit
`app`. `generate` then reads the saved contract and imports no application.

### Method names

| Operation ID | Client member |
| --- | --- |
| `projects.events` | `client.projects.events` |
| `projects.members.updates` | `client.projects.members.updates` |
| `events`, with or without tags | `client.events` |

Set `Router(namespace="projects")` to place the stream under `client.projects`.
Avoid names that collide with another operation or namespace.

To generate only some event streams, set `include-operations = ["operation_id"]` on the
target.

The client documents each method with the operation's `summary` and `description`.
Describe replay and retention there, because the generator cannot infer them.

### SDK provenance

Commit `.canon-app-sdk.json` with the client. It lists the generated files and
records the generator version, options and a hash of the schema. A new generator
version or schema therefore shows up as drift, even if the code stays the same.

## Event discriminators

`OptionalDiscriminatorWarning` means that the tag of an event union is optional in
the schema. A Python default does not make a field required. Clients may then fail
to pick the right variant.

Mark serialized defaults as required on a base class for your events:

```python
from pydantic import BaseModel, ConfigDict


class StreamEvent(BaseModel):
    model_config = ConfigDict(
        json_schema_mode_override="serialization",
        json_schema_serialization_defaults_required=True,
    )
```

Use it only for output models. Request models would get the wrong schema.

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

`ignore` skips only objects with an unknown string tag. Invalid JSON still fails,
and Python still rejects malformed known events. The operation needs a
discriminated union.

## Validation support matrix

| Boundary | Python | TypeScript |
| --- | --- | --- |
| Parameters and JSON request body | Validated by the method call | Static types |
| SSE events | Validated during iteration | JSON decoding and static types |
| HTTP error bodies | [Validate them yourself](01-clients.md#read-other-error-bodies) | [Validate them yourself](01-clients.md#read-other-error-bodies) |

Python enforces `pattern`, `minLength`, `maxLength`, `minimum`, `maximum`,
`exclusiveMinimum`, `exclusiveMaximum` and `multipleOf`. Python decodes UUIDs and timestamps. Check the report for unsupported
formats and limits on arrays and objects. The server must still
validate every request.

## Source diagnostics and CI policy

On any target with SSE, set `strict` to fail on unenforced stream constraints.
Review the report before adding `allow-diagnostics`. Its `generation` data
matches the client manifest, including the selected contract hash.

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

Copy the IDs from the report into the allowance file:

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

A changed constraint gets a new ID and needs a new review. Stale entries and empty
reasons fail. Keep one file per contract and language.

The JSON report lists each diagnostic's `id`, `code`, `pointer`, `message`
and `accepted` status, along with the operation it affects.

## Keep your REST generator

The exported document is OpenAPI 3.2 and contains your REST operations. The
[native transport recipe](03-native-transports.md) shows how to feed it to a
generator that only reads 3.1.

[Back to streaming](../../03-streaming.md)
