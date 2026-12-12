# 6. Client generation

Generate typed clients from your app and fail CI when they drift. Install
`fastapi-canon[codegen]` as a dev dependency.

## What gets generated

| Transport | Generator | Languages |
| --- | --- | --- |
| Application SDK (HTTP, SSE, WebSocket RPC) | `app-sdk` | Python (unreleased), TypeScript |
| Application SDK with WebRTC | `app-sdk` | TypeScript |
| SSE streams | `sse` | Python, TypeScript |
| WebSocket RPC | `websockets` | Python, TypeScript |
| WebRTC sessions | `webrtc` | TypeScript |
| External HTTP client | your OpenAPI tool (Orval, openapi-ts, …) | any |

Choose `app-sdk` for one client grouped by feature. Choose an individual target
when an application needs only that transport's SDK.
The experimental `app-sdk` API may change in a minor release.

## One Python package (unreleased)

Add a target to the [configuration](#configure) and run `fastapi-canon generate`.
This writes `clients/projects_client`. Put `clients` on your import path.
Consumers need Python 3.12+, Pydantic 2, `httpx2` and, for RPC, `websockets`.

```toml
[codegen.targets.python]
generator = "app-sdk"
language = "python"
output = "clients"
package = "projects_client"
client-name = "ProjectsClient"
# include-tags = ["projects"]
```

By default the client includes all HTTP operations, SSE streams and registered
RPC methods. `include-tags` selects HTTP and SSE operations matching any listed
OpenAPI tag. RPC uses the separate OpenRPC contract. For an HTTP-only app,
run `fastapi-canon generate --offline` with just `openapi.json`.

```python
from httpx2 import AsyncClient
from projects_client import ProjectsClient


async def watch(base_url: str, token: str) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        AsyncClient() as http,
        ProjectsClient(base_url, http_client=http, headers=headers) as api,
    ):
        project = await api.projects.get(project_id=1, timeout=5.0)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)
```

Use the [same namespaces](#names) with snake_case keyword arguments.
Pass a Pydantic model or bytes as `body`. A 204 returns `None`.
For a binary response, use `async with api.files.download() as response` and
iterate `response.aiter_bytes()`. Leaving the block releases the response.
Catch `ProblemError` to read `error.problem.status` and `error.problem.code`
on HTTP failures, or `RequestValidationError` for declared validation problems.
Use a single request media type and a separate endpoint for streamed downloads.

HTTP and SSE share headers and the connection pool. A supplied client stays
open after `api.aclose()`. Use `python-http-client = "httpx"` for an `httpx`
client. RPC opens its own sockets on demand and takes `rpc_headers`.
Use `async with api.terminal.connect() as session` for a dedicated channel.

## One TypeScript package

Add the target to your [codegen configuration](#configure).

```toml
[codegen.targets.app]
generator = "app-sdk"
output = "clients/app"
package-name = "@example/api"
```

Generate and build the package from the directory with the codegen configuration.

```console
fastapi-canon generate
pnpm --dir clients/app install
pnpm --dir clients/app build
```

In your frontend, run `pnpm add ./clients/app`, using the path relative to the
frontend's `package.json`.

With the [projects example](../examples/canonical_errors/app.py), one client covers all three operations:

```ts
import { createClient } from "@example/api";

const api = createClient({ baseUrl: "https://api.example.com" });
try {
  const project = await api.projects.get({ project_id: 1 });          // HTTP
  for await (const event of api.projects.events({ project_id: 1 })) { // SSE
    console.log(project.id, event.sequence);
  }
  await api.projects.cancel({ project_id: 1 });                      // RPC
} finally {
  await api.close();
}
```

Every transport takes its parameters by wire name on one input object; an HTTP
request body goes in `body`. Each namespace is a class, so call its methods on
it instead of destructuring them. WebRTC returns a session per connection, e.g.
`await api.clock.connect({ interval_ms: 200 }, { signal, onTrack })`.
Closing the client cancels active requests and streams and closes its sessions.

### RPC connections

Generated unary RPC and message stream methods show their parameter and return
types directly in the SDK.

RPC calls share one connection, opened on first use. It reconnects only with
`rpc: { reconnect: true }`. After it closes for good, the next call opens a new one.

A [dedicated channel](integrations/websockets/01-services.md#dedicated-connections)
runs on a connection of its own per session instead:

```ts
await using terminal = await api.terminal.connect({ signal });
await terminal.write({ data: "ls\n" });
```

`connect()` resolves once a socket to each RPC server is open. The session has
the channel's operations, including its children's, plus `state`, `closed` and
`close()`. It reconnects only with `reconnect: true` and closes when `signal`
aborts or the client closes. RPC failures throw `RpcClientError`, exported from
the package root.

### Authentication

HTTP and SSE send headers, RPC takes query parameters or subprotocols and
WebRTC signaling takes query parameters. An unsupported credential field raises
a `TypeError`. SSE wraps credential-provider failures in a transport error whose
`cause` is the original exception.

```ts
const api = createClient({
  baseUrl,
  auth: {
    async getCredentials({ transport, url, signal }) {
      if (transport === "http" || transport === "sse") {
        return { headers: { Authorization: `Bearer ${await tokens.read(signal)}` } };
      }
      return { query: { ticket: await tokens.socketTicket(url, signal) } };
    },
    onCredentialsExpired: ({ signal }) => tokens.refresh(signal),
  },
});
```

After a 401, HTTP and SSE share one credential refresh across concurrent requests.
GET and HEAD retry once. Other methods return the original failure unless
`auth.allowWriteRetry({ transport, method, url })` explicitly allows a retry for
that endpoint. Enable it only when the operation can safely run twice. A write
that cannot be retried keeps its original 401 if the refresh fails.
RPC reconnects through its own expiry signal.

### Names

Dotted operation IDs become nested members; other operations use their first
tag (default `http` or `streams`). Rename operations and models explicitly:

```toml
[codegen.targets.app.model-names]
Task = "TaskModel"

[codegen.targets.app.operation-names]
"http:projects.get" = "projects.byId"
"rtc:clock" = "studio.clock.connect"
```

The package root exports each model once, next to `problemCodes` and `problemFrom`.
Canon's HTTP `Problem` schema is exported as `HttpProblem`; the runtime `Problem`
also accepts embedded errors. Each member of a discriminated union requires its
tag, even when the Python model defaults it, so the union narrows by that tag.
A model that collides with an SDK export, or whose shape differs between two
contracts, fails generation and names the schema.
`--offline` reads `openapi.json` and any saved `openrpc.json` and `webrtc.json`.

### HTTP conventions

- For several request media types pass `body: { contentType, value }`.
  Multipart files accept `Blob` or `File`.
- JSON responses decode to the declared type, text to `string`, downloads to
  `Blob` and bodyless successes to `undefined`. A declared redirect returns the
  Fetch `Response`. In browsers, manual redirects have status `0` and hide the
  `Location` header. The client cannot distinguish individual redirect codes there.
  HTTP and SSE share the package-root `HttpError` for ordinary HTTP failures.
  A valid Canon `application/problem+json` response throws `ProblemError`.
- Declare successes with explicit status codes. Generation rejects `default` responses,
  success status ranges, custom parameter styles and form
  encodings, structured URL parameters and external references.
- An optional scalar parameter set to `null` is omitted. Required parameters
  and array elements must have a non-nullable wire type.
- Types describe the wire shape; responses are not validated at runtime.

## Configure

`fastapi-canon.toml` (or `[tool.fastapi-canon.codegen]` in `pyproject.toml`):

```toml
[codegen]
version = 2
app = "backend.app:create_app"
contracts = "contracts"

[codegen.targets.streams]
generator = "sse"
language = "typescript"
output = "frontend/src/api/streams"

[codegen.targets.rpc]
generator = "websockets"
language = "python"
package = "backend_client"
output = "clients/rpc"

[codegen.targets.http]
generator = "external"
generate-command = ["pnpm", "--dir", "frontend", "run", "api:generate"]
check-command = ["pnpm", "--dir", "frontend", "run", "api:check"]
```

Point your HTTP generator at `contracts/openapi.json`. External commands run
without a shell; Canon does not manage their output.
The same file can hold the application's [check settings](07-error-checking.md#several-applications).

## Run

```console
fastapi-canon generate                  # export contracts, write clients
fastapi-canon generate --check --diff   # CI: fail on drift, show the diff
fastapi-canon generate --target rpc     # one target
fastapi-canon generate --offline        # read saved contracts for the selected native targets
```

Exit codes: `0` clean, `1` drift, `2` error. Add `--format json` for a machine
report. Commit contracts and clients together.

Generated files are tracked in an ownership manifest: handwritten files next to
them are never touched, and stale generated files are removed.

## Errors in clients

Every client raises `ProblemError` with a subclass per declared error. Classes
from different clients are distinct. Generated TypeScript SSE and RPC clients
export `problemFrom`, which reads the problem from either client's errors and
from an SSE `HttpError` whose body is a problem:

```ts
import { problemFrom } from "./generated-rpc/index.js";

const problem = problemFrom(error); // Problem | null
if (problem?.code === "invalid_credentials") showSignIn();
```

It returns `null` for network failures, other exceptions and malformed bodies.

## Go deeper

- [SSE options](integrations/sse/02-codegen.md): selecting operations, strict diagnostics
- [WebSocket clients](integrations/websockets/08-clients.md)
- Custom generators: register a `fastapi_canon.codegen.generators.Generator`
  under the `fastapi_canon.generators` entry-point group
- [Contract export API](22-contracts.md)

---

Previous: [5. Composition](05-composition.md) · [Learning path](README.md) · Next: [7. Error checking](07-error-checking.md)
