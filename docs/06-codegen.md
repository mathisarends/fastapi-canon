# 6. Client generation

Install `fastapi-canon[codegen]`. The default generator groups operations by namespace.

## Configure

Save either or both targets in `fastapi-canon.toml` next to the
[quickstart](01-quickstart.md) app. Use separate directories.
In `pyproject.toml`, prefix tables with `tool.fastapi-canon.`

```toml
[codegen]
version = 2
app = "src.app:app"

[codegen.targets.python]
language = "python"
output = "clients/python"
package = "projects_client"
client-name = "ProjectsClient"

[codegen.targets.web]
language = "typescript"
output = "clients/web"
package-name = "@example/projects"
```

Run `uv run fastapi-canon generate`. Omit `transports` to include all supported
transports, or set `transports = ["http", "sse"]` on a target. HTTP and SSE
read `openapi.json`, `websocket` reads `openrpc.json` and `webrtc` (TypeScript)
reads `webrtc.json`. For `--offline`, save the selected contracts.

`client-name` names the Python class or the TypeScript interface returned
by `createClient`.

Both targets accept `include-tags = ["projects"]`
and `include-operations = ["projects.get", "projects.events"]` for HTTP and SSE.
Operations must match a selected tag and ID when both filters are set. Unknown
tags and missing or excluded IDs fail generation. These filters leave WebSockets unchanged.

For [typed socket sessions](integrations/websockets/05-sockets.md#configure-a-typescript-session),
set `bindings = ["room_binding:BINDING"]` on a target with WebSockets.
Keep the binding module next to the configuration or install a named binding.

Set `include-bundles = ["sales"]` on an `app-sdk` target to select the
[bundles](05-composition.md#bundles) that own its endpoints.
Names must match installed bundles unambiguously. Canon applies tag and
operation filters afterwards. Bundle names add no client namespace.

Commit `contracts/bundles/<target>.json` alongside the full contracts. Run
`generate` online after changing the bundle selection so `--offline` can
use the new snapshot.

## One Python package

Add `clients/python` to the import path. Install Pydantic 2 on Python 3.12+,
`httpx2` for HTTP and SSE, and `websockets` for WebSockets.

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

OpenAPI `uuid` becomes `uuid.UUID`, and `date-time` becomes a timezone-aware `datetime.datetime`.

Outside a context manager, call `await api.aclose()` or `await terminal.aclose()`.
HTTP and SSE share `headers` and a pool. Close any injected `http_client`
yourself. For HTTPX, set `python-http-client = "httpx"`.

Use `timeout_seconds` for HTTP and SSE on a shared pool.

```python
api = ProjectsClient(base_url, http_client=pool, timeout_seconds=10.0)
await api.projects.get(project_id=1)
await api.projects.get(project_id=1, timeout_seconds=120.0)
```

By default the [pool timeout](integrations/sse/01-clients.md#python-http-library) applies. Configure WebSockets separately.

For rotating credentials, pass async callbacks to the same client.

```python
from projects_client import ClientAuth

auth = ClientAuth(get_credentials=read_headers, on_credentials_expired=renew_session)
async with ProjectsClient(base_url, http_client=http, auth=auth) as api:
    project = await api.projects.get(project_id=1)
```

Both callbacks receive `AuthContext` with `transport` and `url`. Return a header
mapping from `read_headers`. Renew with the underlying HTTP client or return
`False` to decline. Concurrent requests share one refresh.

On 401, renewal retries GET, HEAD and rejected handshakes once. For browsers, see the
[TypeScript client](26-typescript-client.md#authentication).

## One TypeScript package

```console
pnpm --dir clients/web install
pnpm --dir clients/web build
```

Install the package from your frontend with `pnpm add ./clients/web`.

```ts
import { createClient } from "@example/projects";

const api = createClient({ baseUrl: "http://127.0.0.1:8000" });
try {
  const project = await api.projects.get({ projectId: 1 });
  for await (const event of api.projects.events({ projectId: project.id })) {
    console.log(event.sequence);
  }
  await api.projects.cancel({ projectId: project.id });
} finally {
  await api.close();
}
```

Use camelCase for parameters and model fields. Put request data in `body`.
Dictionary keys and wire names stay unchanged. `api.close()` cancels
active requests and event streams.

## WebSocket connections

WebSocket calls open their connection on first use. For a
[session connection](integrations/websockets/01-methods-and-namespaces.md#session-connections),
call `connect()` first. Closing the client also closes its sessions.

```python
async with api.terminal.connect(reconnect=True) as terminal:
    await terminal.write(data="ls\n")
```

```ts
await using terminal = await api.terminal.connect({ signal, reconnect: true });
await terminal.write({ data: "ls\n" });
```

Reconnection is off by default. For shared connections, pass
`websocket=WebSocketOptions(reconnect=True, reconnect_max_attempts=5)` in Python
or `websocket: { reconnect: true, reconnectMaxAttempts: 5 }` in TypeScript.
Sessions opt in separately and expose `state` and `closed`.

To let another library open a [socket](integrations/websockets/05-sockets.md), ask for its URL:

```python
url = api.browser.rfb_url(browser_id="one")
```

```ts
const url = api.browser.rfbUrl({ browserId: "one" });
```

You own that connection. The client's auth, reconnection and `close()` do not cover it.

## Names

Use `api.projects.delete()` in both languages and `api.projects.getById()`
or Python's `api.projects.get_by_id()`. An operation without a namespace lives
on the client, for example `api.health()`. Tags only filter operations.
Find names and overrides under `operations` in `.canon-app-sdk.json`.

```toml
[codegen.targets.web.operation-names]
"http:projects.get" = "projects.byId"

[codegen.targets.web.model-names]
Task = "TaskModel"
```

Import models from the package root. Supply the tag on each discriminated
union member, even if the server gives it a default.

## Errors in clients

Catch `ApiError` from the package root and branch on `error.code`. Read
`error.message`, `error.status` (when available) and `error.issues`. For declared
extensions use `error.problem` on `ProblemError` or
[`problemFrom(error)`](26-typescript-client.md#problems) in TypeScript.

| Error | Meaning |
| --- | --- |
| `ApiError` | Base of every error below |
| `ProblemError` | Declared problem |
| `HttpError` | Other HTTP failure |
| `ProtocolError` | Unexpected response format |
| `TransportError` | No usable answer arrived |
| `WebSocketError` | Any WebSocket failure other than a problem |
| `WebSocketRemoteError` | Undeclared remote rejection |
| `WebSocketConnectError` | Connection failed. Stop retrying on `error.permanent`. |

Read the numeric close code from `close_code` or `closeCode` and the JSON-RPC
number from `numeric_code` or `numericCode`. WebSocket errors like
`WebSocketProjectMissingError` are exported by name. See
`__cause__` (Python) or `cause` (TypeScript).

## Run

```console
uv run fastapi-canon generate --target web
uv run fastapi-canon generate --offline
uv run fastapi-canon generate --check --diff
```

Repeat `--target` to select outputs. Otherwise all run, including external commands.

For live exports, `--app` overrides `codegen.app`, which overrides the
[project `app`](22-contracts.md#application-target-rules).
Use `--offline` or omit all three for saved contracts.

Commit clients, manifests and contracts.
`--check --diff` leaves clients unchanged and exits with `0` for clean, `1` for drift
or `2` for errors. Regeneration preserves handwritten files. After an interruption, keep any `.pending` file and rerun generation.
Configure [SSE diagnostics](integrations/sse/02-codegen.md#source-diagnostics-and-ci-policy) separately.

If `--diff` reports that only line endings differ, run `uv run fastapi-canon generate`.
Keep LF on checkout with these `.gitattributes` rules.

```gitattributes
contracts/** text eol=lf
clients/python/** text eol=lf
clients/web/** text eol=lf
```

## Several services in one repository

Give each service its own configuration and pass them together. The highest exit
code wins. `--target` needs a single `--config`.

```console
uv run fastapi-canon generate --check --config kernel/fastapi-canon.toml --config browser/fastapi-canon.toml --config browser/kernel.toml
```

To generate a client from another service's contracts, add a configuration without
`app` and point `contracts` at that service's committed directory.

```toml
# browser/kernel.toml
[codegen]
version = 2
contracts = "../kernel/contracts"

[codegen.targets.kernel]
language = "python"
output = "clients"
package = "browser_client.kernel"
client-name = "KernelClient"
```

Import `KernelClient` from `clients.browser_client.kernel` in your application or
`browser_client.kernel` with `clients` on your import path. Sibling packages
may share `output`, including `"."`.
Use separate configurations for nested packages.

Two apps in one package keep their configuration files side by side, each with its
own `name`, `contracts` and `output`. `check composition` and
[`check errors`](07-error-checking.md#several-applications) also accept `--config`
several times.

## Go deeper

- [TypeScript authentication and HTTP](26-typescript-client.md)
- [SSE](integrations/sse/02-codegen.md) and [WebSocket](integrations/websockets/08-clients.md) clients
- [Contract export](22-contracts.md) and [other generators](22-contracts.md#client-generation)

---

Previous: [5. Composition](05-composition.md) · [Learning path](README.md) · Next: [7. Error checking](07-error-checking.md)
