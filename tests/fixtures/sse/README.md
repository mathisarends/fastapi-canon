# Test fixtures

The committed OpenAPI documents are regression fixtures for the example apps and
client generators:

| Fixture | Source app |
| --- | --- |
| `examples/sse/agent_runs/contracts/openapi.json` | `examples.sse.agent_runs:app` |
| `contracts/openapi.json` | `tests.fixtures.sse.models_app:app` |

Regenerate each document and its clients with the `fastapi-canon.toml` next to it:

```console
uv run --frozen fastapi-canon generate --config tests/fixtures/sse/fastapi-canon.toml
```

Golden snapshot tests use the locked environment; dependency compatibility tests
export fresh contracts and generate fresh clients for the versions under test.

`integration_app.py` and `compat-client.ts` exercise live HTTP streams and cleanup.
