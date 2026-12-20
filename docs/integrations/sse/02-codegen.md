# Contracts and client generation

For one client with HTTP, SSE and RPC, use the [app SDK](../../06-codegen.md).
This page covers the standalone SSE clients. Install `fastapi-canon[codegen]`.

## Export and generate

Configure the schema and its clients in `pyproject.toml`, or in another TOML file
that you pass with `--config`:

```toml
[tool.fastapi-canon.sse]
app = "myapp.main:app"            # optional; omit for an externally supplied schema
schema = "contracts/openapi.json"

[[tool.fastapi-canon.sse.clients]]
language = "typescript"
output = "web/src/generated"

[[tool.fastapi-canon.sse.clients]]
language = "python"
output = "sdk/generated"
python-http-client = "httpx"      # optional, Python only
```

```sh
uv run fastapi-canon sse sync                  # export the schema and write every client
uv run fastapi-canon sse sync --check --diff   # check in CI without writing
```

Paths are relative to the configuration file. `app` also accepts a synchronous
factory. Use a separate output directory for each client. The generator only
removes files that it wrote itself.

| Exit code | Meaning |
| --- | --- |
| 0 | Up to date |
| 1 | Drift |
| 2 | Invalid input, or a rejected diagnostic with `--strict` |

| Client | Needs |
| --- | --- |
| TypeScript | No runtime dependencies |
| Python with HTTPX | Python 3.12+, `httpx>=0.28`, `pydantic>=2.11.2` |
| Python with HTTPX2 | `httpx2>=2.13.1,<3` instead of `httpx` |

### Run the steps separately

```sh
uv run fastapi-canon sse schema --app myapp.main:app --output openapi.json
uv run fastapi-canon sse generate --schema openapi.json --language python --output sdk/generated
uv run fastapi-canon sse check --app myapp.main:app --schema openapi.json \
  --language python --output sdk/generated
```

Pass the same options to `check` as to `generate`, including
`--python-http-client httpx2`. Omit `--app` if another service owns the contract.

### Method names

| Operation ID | Client member |
| --- | --- |
| `projects.events` | `client.projects.events` |
| `projects.members.updates` | `client.projects.members.updates` |
| `events` with the tag `projects` | `client.projects.events` |
| `events` without a tag | `client.streams.events` |

A few top-level groups, such as `client` and `runtime`, are reserved. Generation
fails with the conflicting name.

To generate only some streams, repeat `--include-operation OPERATION_ID` or set
`include-operations = ["operation_id"]` on the client.

The client documents each method with the operation's `summary` and `description`.
Describe replay and retention there, because the generator cannot infer them.

### SDK provenance

Commit `.fastapi-canon-sse.json` with the client. It lists the generated files and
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
| Python | Raises `StreamParseError` | `RequestOptions(unknown_events="ignore")` |
| TypeScript | Passes it to your loop | `{ unknownEvents: "ignore" }` |

```python
from generated import RequestOptions

options = RequestOptions(unknown_events="ignore")
async for event in client.runs.run_events(run_id="run_abc", options=options):
    ...
```

```typescript
for await (const event of client.agentRuns.streamRunEvents(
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
`exclusiveMinimum`, `exclusiveMaximum` and `multipleOf`. Formats and limits on
arrays or objects are reported as diagnostics instead. The server must still
validate every request.

## Source diagnostics and CI policy

The generator warns about schema rules that a client does not enforce. Add
`--strict` to fail on them, and record the ones you accept:

```sh
uv run fastapi-canon sse check --schema openapi.json --language python \
  --output generated --diagnostics reports/python.json --strict \
  --allow-diagnostics reviewed-python.json
```

Copy the IDs from the report into the allowance file:

```json
{
  "allow": [
    {
      "id": "unsupported-constraint:<copy the exact ID from the report>",
      "reason": "Reviewed upstream UUID validation; client remains a string."
    }
  ]
}
```

A changed constraint gets a new ID and needs a new review. Stale entries and empty
reasons fail. Keep one file per contract and language.

`strict`, `diagnostics` and `allow-diagnostics` also work as client settings in
TOML. The JSON report lists each diagnostic's `id`, `code`, `pointer`, `message`
and `accepted` status, along with the operation it affects.

## Keep your REST generator

The exported document is OpenAPI 3.2 and contains your REST operations. The
[native transport recipe](03-native-transports.md) shows how to feed it to a
generator that only reads 3.1.

[Back to streaming](../../03-streaming.md)
