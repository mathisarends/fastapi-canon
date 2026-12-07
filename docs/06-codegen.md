# 6. Client generation

Generate typed clients from your app and fail CI when they drift. Install
`fastapi-canon[codegen]` as a dev dependency.

## What gets generated

| Transport | Generator | Languages |
| --- | --- | --- |
| Application SDK (HTTP, SSE, WebSockets, WebRTC) | `app-sdk` | TypeScript |
| SSE streams | `sse` | Python, TypeScript |
| WebSocket RPC | `websockets` | Python, TypeScript |
| WebRTC sessions | `webrtc` | TypeScript |
| External HTTP client | your OpenAPI tool (Orval, openapi-ts, …) | any |

Choose `app-sdk` for one client grouped by feature. Choose an individual target
when an application needs only that transport's SDK.

## One TypeScript package

Add this target to the configuration below and run `fastapi-canon generate`.
Install its development dependency with `pnpm --dir clients/app install`, then
run `pnpm --dir clients/app build` and link the package to your frontend.

```toml
[codegen.targets.app]
generator = "app-sdk"
output = "clients/app"
package-name = "@example/api"
model-names = { Problem = "HttpProblem" }
```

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

Wire fields keep their contract spelling across transports. WebRTC returns a session
per connection, e.g. `await api.clock.connect({ interval_ms: 200 }, { signal, onTrack })`.
Closing the client cancels active requests and streams and closes its sessions.

Configure authentication once. HTTP and SSE send headers, RPC accepts query
parameters or subprotocols, and WebRTC signaling accepts query parameters:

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

HTTP and SSE report the original 401 after refresh. Concurrent requests share
one refresh and callers decide which requests to repeat. RPC uses its native
credential-expiry signal. Browsers hide the status of a rejected WebRTC
WebSocket handshake. Each new connection asks for fresh credentials.

Dotted operation IDs become nested members. Other HTTP operations use the first
tag (default `http`), and other SSE operations use the first tag (default
`streams`). Override names or resolve collisions explicitly:

```toml
[codegen.targets.app.operation-names]
"http:projects.get" = "projects.byId"
"rtc:clock" = "studio.clock.connect"
```

Import named models from the package root across all four transports. The runtime
`Problem` accepts embedded errors. Canon's HTTP schema requires `status`, so the
configuration above exports it as `HttpProblem`. Name collisions fail generation
and identify the schema to rename. Different wire definitions with the same name
must be disambiguated in the source contracts. The package also exports
`problemCodes` and `problemFrom`.
Its `src/features/` contains the domain APIs and `src/runtime/` contains the
transports present in the contracts. `--offline` reads `openapi.json` and any
saved `openrpc.json` and `webrtc.json` in the same contract directory.

### HTTP conventions

- Pass scalar path parameters on the input object. Use wire names in `query`
  and `headers`. Query arrays repeat their key. Pass a per-call `signal` in options.
  Browser cookies use the client's Fetch `credentials` setting.
- Pass `body` for a single request media type. For several media types use
  `body: { contentType, value }`. Multipart files accept `Blob` or `File`.
- JSON responses decode to the declared type, text to `string`, downloads to
  `Blob` and bodyless successes to `undefined`. A declared 307 returns
  the Fetch `Response` (possibly an opaque redirect). A declared 304 returns
  `undefined`. HTTP failures
  carry a Canon Problem or an `HttpError` with its status and details.
- Use exact response status codes. The generator rejects other redirects,
  status ranges, custom parameter styles and form encodings, structured URL
  parameters, repeated headers and external references.
  JSON Schema model types describe the wire shape. Runtime JSON parsing checks
  syntax; the server enforces schema constraints.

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
