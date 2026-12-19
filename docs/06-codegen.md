# 6. Client generation

Install `fastapi-canon[codegen]` for development. The experimental `app-sdk`
groups HTTP, SSE and WebSocket RPC by feature in Python and TypeScript.
[0.38.0](24-upgrading.md#upgrade-to-0380) adds Python session
renewal, relative browser URLs, operation filters and `TransportError`.

## Configure

Save either or both targets in `fastapi-canon.toml` next to the
[quickstart](01-quickstart.md) app. Give each a separate directory.
In `pyproject.toml`, prefix tables with `tool.fastapi-canon.`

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

Run `uv run fastapi-canon generate`. Both targets accept `include-tags = ["projects"]`
and `include-operations = ["projects.get", "projects.events"]` for HTTP and SSE.
Operations must match a selected tag and ID when both filters are set. Unknown
tags and missing or excluded IDs fail generation. RPC keeps its own contract.

## One Python package

Add `clients/python` to the import path. Install Pydantic 2 and `httpx2` on
Python 3.12+, plus `websockets` for RPC.

```python
from projects_client import ProjectsClient


async def watch(base_url: str) -> None:
    async with ProjectsClient(base_url) as api:
        project = await api.projects.get(project_id=1)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)
```

Use snake_case keywords and one request media type per endpoint. Pass a model
or bytes as `body`. A 204 returns `None`. For downloads, iterate
`response.aiter_bytes()` inside `async with api.files.download() as response`.

[Canon 0.36.0](24-upgrading.md#upgrade-to-0360) maps OpenAPI `uuid` to
`uuid.UUID` and `date-time` to timezone-aware `datetime.datetime`.

HTTP and SSE share `headers` and a pool. Close any injected `http_client`
yourself. For HTTPX, set `python-http-client = "httpx"`. Use `rpc_headers` for RPC.

For rotating credentials, pass async callbacks to the same client.

```python
from projects_client import ClientAuth

auth = ClientAuth(get_headers=read_headers, on_credentials_expired=renew_session)
async with ProjectsClient(base_url, http_client=http, auth=auth) as api:
    project = await api.projects.get(project_id=1)
```

Both callbacks receive an `AuthContext` with `transport` and `url`. Use the
underlying HTTP client for renewal. Concurrent requests share one refresh.
GET and HEAD retry once on 401. Writes and sent RPC calls are never replayed.
A rejected RPC handshake can retry once on 401. After a `1008` close with
`credentials_expired`, the next call renews and reconnects.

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

Use wire names and put request data in `body`. `api.close()` cancels active
requests and streams.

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
Inspect `operations` in the target's `.canon-app-sdk.json` to trace a route
and operation ID to its generated method. Use the same keys for overrides.

```toml
[codegen.targets.web.operation-names]
"http:projects.get" = "projects.byId"

[codegen.targets.web.model-names]
Task = "TaskModel"
```

Import models from the package root. Supply the tag on each discriminated
union member, even if the server gives it a default.

## Permissions (unreleased)

Import [permission enums](05-composition.md#permissions-unreleased) from the
package root. The Python SDK exports a `StrEnum`. TypeScript exports a constant
object and its string union type under the same name.

```python
from notes_client import Notes

show_delete = Notes.DELETE in account.permissions
```

```ts
import { Notes } from "@example/notes";

const showDelete = account.permissions.includes(Notes.DELETE);
```

The application supplies the account. The server checks every request,
including any additional gates. Regenerate from the exported OpenAPI document
to pick up changes to enum names or values.

## Errors in clients

Catch `ProblemError` and inspect `error.problem.code`. For HTTP validation
errors, Python exposes `RequestValidationError` and `error.problem.errors`.
TypeScript's `problemFrom(error)` reads Canon problems across generated
clients and returns `null` for unrelated failures.
Both packages export `TransportError` for connection failures. The original
HTTP error is available as `__cause__` in Python and `cause` in TypeScript.

## Run

```console
uv run fastapi-canon generate --target web
uv run fastapi-canon generate --offline
uv run fastapi-canon generate --check --diff
```

Commit clients with their contracts. `--offline` uses saved contracts.
`--check --diff` writes nothing and exits with `0` for clean, `1` for drift
or `2` for errors. Regeneration removes stale owned files and keeps handwritten files.

## Go deeper

- [TypeScript authentication and HTTP](26-typescript-client.md)
- Standalone [SSE](integrations/sse/02-codegen.md) and [WebSocket](integrations/websockets/08-clients.md) clients
- [Contract export](22-contracts.md) and [other generators](22-contracts.md#client-generation)

---

Previous: [5. Composition](05-composition.md) · [Learning path](README.md) · Next: [7. Error checking](07-error-checking.md)
