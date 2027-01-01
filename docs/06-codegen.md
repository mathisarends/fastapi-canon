# 6. Client generation

Install `fastapi-canon[codegen]`.

## Configure

Save as `fastapi-canon.toml`:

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

| Target option | Effect |
| --- | --- |
| `transports = ["http", "sse"]` | Select transports (default all). |
| `include-tags`, `include-operations` | Filter HTTP and SSE by both. |
| `include-features = ["sales"]` | Select [features](05-composition.md#features) |
| `python-http-client = "httpx"` | HTTPX instead of HTTPX2 |
| `unknown-fields = "keep"` | Resend undeclared Python fields unless forbidden |
| `bindings = ["room_binding:BINDING"]` | [Typed socket sessions](websockets/05-sockets.md#configure-a-typescript-session) |
| `tanstack-query = true` | [Query and mutation options](27-tanstack-query.md) for TypeScript |

## One Python package

Install Pydantic 2, `httpx2` and `websockets`. [WebRTC relays](11-webrtc.md#relay-and-test-from-python)
require `fastapi-canon`. Use the full import path for `package`.

```python
from projects_client import ProjectsClient
from projects_client.projects import Project


async def watch(base_url: str) -> None:
    async with ProjectsClient(base_url) as api:
        project: Project = await api.projects.get(project_id=1)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)
```

```python
api = ProjectsClient(base_url, http_client=pool, timeout_seconds=10.0)
await api.projects.get(project_id=1, timeout_seconds=120.0)
```

Downloads stream: `async with api.files.download() as response`, then
`response.aiter_bytes()`. Close an injected `http_client` yourself.

### Credential renewal

```python
from projects_client import ApiError, ClientAuth

auth = ClientAuth(get_credentials=read_headers, on_credentials_expired=renew_session)
async with ProjectsClient(base_url, http_client=http, auth=auth) as api:
    try:
        project = await api.projects.get(project_id=1)
    except ApiError as error:
        if error.renewal == "rejected":
            prompt_for_login()
        else:
            raise
```

`renew_session` may call HTTP methods on `api`. Nested 401s skip renewal.

See [renewal outcomes](15-authentication.md#credential-renewal).

### Defaults

```python
settings = Settings(title="Home")
settings.retries  # 3
settings.tags = ["new"]  # append() on an unset default is not sent
await api.settings.save(body=settings)  # {"title": "Home", "tags": ["new"]}
await api.events.send(body=Ping(value=3))  # {"type": "ping", "value": 3}
```

## One TypeScript package

```console
pnpm --dir clients/web install
pnpm --dir clients/web build
pnpm --dir clients/web exec tsc --noEmit --noUncheckedIndexedAccess
```

```ts
import { createClient } from "@example/projects";
import type { Project } from "@example/projects/projects";

const api = createClient({ baseUrl: "http://127.0.0.1:8000" });
try {
  const project: Project = await api.projects.get({ projectId: 1 });
  for await (const event of api.projects.events({ projectId: project.id })) {
    console.log(event.sequence);
  }
  await api.projects.cancel({ projectId: project.id });
} finally {
  await api.close();
}
```

Use Pydantic's `BaseModel` directly. [TypeScript](26-typescript-client.md) uses camelCase
for parameters and declared fields. Wire names, tags and dictionary keys stay unchanged.

```python
from pydantic import BaseModel


class Payment(BaseModel):
    bank_id: int
```

```ts
const payment: Payment = { bankId: 42 }; // JSON: {"bank_id":42}
```

## HTTP retries

```python
async with ProjectsClient(base_url, retry_attempts=2) as api:
    await api.tasks.rename(task_id=42, title="Updated")
```

```ts
const api = createClient({ baseUrl, retryAttempts: 2 });
await api.tasks.rename({ taskId: 42, title: "Updated" });
```

| Setting | Effect |
| --- | --- |
| Default | Zero extra attempts, even for GET |
| `2` | Up to two extra sends on network failure before a response, only for [declared operations](20-routers.md#http-idempotence) |
| Streaming or multipart upload | No transport retries |
| Credential refresh | Separate policy, same remaining transport budget |

## WebSocket connections

Calls connect lazily. A
[session](websockets/01-methods-and-namespaces.md#session-connections) connects explicitly:

```python
async with api.terminal.connect(reconnect=True) as terminal:
    await terminal.write(data="ls\n")
```

```ts
await using terminal = await api.terminal.connect({ signal, reconnect: true });
await terminal.write({ data: "ls\n" });
```

Pass path variables of a [router's WebSocket](websockets/01-methods-and-namespaces.md#connections)
to `connect()`. Such a router needs a `namespace`:

```python
async with api.projects.connect(project_id=42, reconnect=True) as project:
    await project.rename(title="Updated")
```

```ts
await using project = await api.projects.connect({ projectId: 42 }, { reconnect: true });
await project.rename({ title: "Updated" });
```

Shared connections reconnect with `websocket=WebSocketOptions(reconnect=True)` or
`websocket: { reconnect: true }`.

Build a [socket](websockets/05-sockets.md) URL with typed path variables. You manage the connection.

```python
url = api.browser.rfb_url(browser_id=4)
```

```ts
const url = api.browser.rfbUrl({ browserId: 4 });
```

## Names

`projects.get_by_id` becomes `api.projects.get_by_id()` in Python and `api.projects.getById()`
in TypeScript. TypeScript also converts each segment of `operation-names` to camelCase.
Shared types live in the nearest common package.

```toml
[codegen.targets.web.operation-names]
"http:projects.get" = "projects.by_id"  # api.projects.byId()

# Avoid a collision with namespace "task".
[codegen.targets.python.model-names]
Task = "TaskModel"
```

## Errors in clients

```python
from projects_client import ApiError
from projects_client.projects import GetErrors, ProjectMissingError

try:
    await api.projects.get(project_id=0)
except GetErrors as error:
    if isinstance(error, ProjectMissingError):
        print(error.problem.detail)
    else:
        raise
except ApiError as error:
    print(error.code, error.status, error.issues)
```

Only declared errors (including gates) get tuples. Catch `EventsErrors` around
the SSE loop and `CancelErrors` around the WebSocket call.

Python input errors include `ValueError` (path segment `".."`) and
`PydanticSerializationError` (unpaired surrogate in JSON).

| Error | Meaning |
| --- | --- |
| `ApiError` | Base of every error below |
| `ProblemError` | Valid problem response or event |
| `HttpError` | Other HTTP failure |
| `ProtocolError` | Unexpected status, media type (including downloads) or body. HTTP sets `error.status`. |
| `TransportError` | No usable answer arrived |
| `WebSocketError` | Any WebSocket failure other than a problem |
| `WebSocketRemoteError` | Undeclared remote rejection |
| `WebSocketConnectError` | Connection failed. Stop retrying on `error.permanent`. |

## Run

```console
uv run fastapi-canon generate --target web
uv run fastapi-canon generate --check --diff
uv run fastapi-canon generate --offline
```

- `--check` exits 0 when clean, 1 on drift and 2 on errors.
- `--offline` reads the saved `contracts/` instead of the app.
- Commit clients, manifests and contracts. Keep LF line endings:

```gitattributes
contracts/** text eol=lf
clients/python/** text eol=lf
clients/web/** text eol=lf
```

## Several services in one repository

```console
uv run fastapi-canon generate --check --config kernel/fastapi-canon.toml --config browser/fastapi-canon.toml --config browser/kernel.toml
```

Reuse saved contracts without `app`:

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

---

Previous: [5. Application](05-composition.md) · [Docs](README.md) · Next: [7. Error checking](07-error-checking.md)
