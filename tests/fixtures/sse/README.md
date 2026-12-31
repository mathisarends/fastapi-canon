# Test fixtures

Regenerate the SSE contracts and clients from the repository root.

| Fixture | Source app |
| --- | --- |
| `agent_runs/contracts/openapi.json` | `tests.fixtures.sse.agent_runs:app` |
| `contracts/openapi.json` | `tests.fixtures.sse.models_app:app` |

```console
uv run --frozen fastapi-canon generate --config tests/fixtures/sse/agent_runs/fastapi-canon.toml
uv run --frozen fastapi-canon generate --config tests/fixtures/sse/fastapi-canon.toml
```

Golden snapshot tests use the locked environment; dependency compatibility tests
export fresh contracts and generate fresh clients for the versions under test.

`integration_app.py` and `compat-client.ts` exercise live HTTP streams and cleanup.
