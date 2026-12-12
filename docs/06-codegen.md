# 6. Client generation

Generate one client per language from your FastAPI app. Both clients group
HTTP, SSE and WebSocket RPC by feature. WebRTC is TypeScript-only.

The experimental `app-sdk` supports Python and `include-tags` from Canon 0.35.0.
Install `fastapi-canon[codegen]` as a development dependency.

## Configure

Save `fastapi-canon.toml` next to the [quickstart](01-quickstart.md) app.
Keep either target or both. Each target needs its own output directory.
For `pyproject.toml`, prefix the tables with `tool.fastapi-canon.`

```toml
[codegen]
version = 2
app = "src.app:app"

[codegen.targets.python]
generator = "app-sdk"
language = "python"
output = "clients/python"
package = "projects_client"
client-name = "ProjectsClient"

[codegen.targets.web]
generator = "app-sdk"
language = "typescript"
output = "clients/web"
package-name = "@example/projects"
```

Run `uv run fastapi-canon generate`. To limit HTTP and SSE methods, add
`include-tags = ["projects"]` to a target. A method is included if any of its tags
match. Unknown tags fail generation. RPC and WebRTC use separate
contracts and keep all their operations.

## One Python package

Put `clients/python` on the import path. Consumers need Python 3.12+, Pydantic 2,
`httpx2` and, for RPC, `websockets`.

```python
from projects_client import ProjectsClient


async def watch(base_url: str) -> None:
    async with ProjectsClient(base_url) as api:
        project = await api.projects.get(project_id=1)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)
```

Use snake_case keyword arguments. Pass a model or bytes as `body`. For downloads,
use `async with api.files.download() as response` and iterate `response.aiter_bytes()`.
A 204 returns `None`. Use one request media type per endpoint.

In the unreleased Python SDK, OpenAPI strings with `format: uuid` become
`uuid.UUID` and `format: date-time` becomes timezone-aware `datetime.datetime`.
Pass these objects directly in models and HTTP parameters. Timestamps need
an RFC 3339 offset or `Z`. Naive datetimes are rejected. Plain strings stay `str`.

HTTP and SSE share `headers` and a pool. An injected `http_client` stays open
after `api.aclose()`. Set `python-http-client = "httpx"` to use HTTPX instead
of HTTPX2. Pass WebSocket headers separately as `rpc_headers`.

## One TypeScript package

```console
pnpm --dir clients/web install
pnpm --dir clients/web build
```

Add the built package to your frontend with `pnpm add ./clients/web`, adjusting
the path relative to its `package.json`.

```ts
import { createClient } from "@example/projects";

const api = createClient({ baseUrl: "http://127.0.0.1:8000" });
try {
  const project = await api.projects.get({ project_id: 1 });
  for await (const event of api.projects.events({ project_id: project.id })) {
    console.log(event.sequence);
  }
  await api.projects.cancel({ project_id: project.id });
} finally {
  await api.close();
}
```

Call methods on their namespace. Use wire names in the input object and put
request data in `body`. A 204 returns `undefined`, downloads return a `Blob`.
Responses are typed at compile time. Closing the client cancels active requests
and streams and closes its sessions.

## RPC connections

Shared RPC calls open a socket on first use. For a
[dedicated channel](integrations/websockets/01-services.md#dedicated-connections),
open a session first. Closing the client also closes its sessions.

```python
async with api.terminal.connect() as terminal:
    await terminal.write(data="ls\n")
```

```ts
await using terminal = await api.terminal.connect({ signal });
await terminal.write({ data: "ls\n" });
```

TypeScript sessions expose `state`, `closed` and `close()`. Enable reconnection
with `rpc: { reconnect: true }` for shared calls or `connect({ reconnect: true })`
for a session.

## Names

`projects.get` becomes `api.projects.get`. An undotted HTTP or SSE operation
uses its first tag, falling back to `http` or `streams`. Override names per target.

```toml
[codegen.targets.web.operation-names]
"http:projects.get" = "projects.byId"

[codegen.targets.web.model-names]
Task = "TaskModel"
```

Import models from the package root. Supply the tag on each discriminated
union member, even if the server gives it a default.

## Errors in clients

Catch `ProblemError` and inspect `error.problem.code`. For HTTP validation
errors, Python exposes `RequestValidationError` and `error.problem.errors`.
TypeScript's `problemFrom(error)` reads Canon problems across generated
clients and returns `null` for unrelated failures.

## Run

```console
uv run fastapi-canon generate --target web
uv run fastapi-canon generate --offline
uv run fastapi-canon generate --check --diff
```

`--offline` reads saved contracts. Commit the contracts and clients together.
In CI, `--check --diff` reports drift without writing files. Exit codes are
`0` for clean, `1` for drift and `2` for errors. Regeneration removes stale
owned files and preserves handwritten files.

## Go deeper

- [TypeScript authentication, HTTP and WebRTC](26-typescript-client.md)
- Standalone [SSE](integrations/sse/02-codegen.md) and [WebSocket](integrations/websockets/08-clients.md) clients
- [Contract export](22-contracts.md) and [other generators](22-contracts.md#client-generation)

---

Previous: [5. Composition](05-composition.md) · [Learning path](README.md) · Next: [7. Error checking](07-error-checking.md)
