# 6. Client generation

Generate Python and TypeScript SDKs. Install `fastapi-canon[codegen]`.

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
| `transports = ["http", "sse"]` | Only these transports. The default is all. |
| `include-tags`, `include-operations` | Filter HTTP and SSE operations. Both must match. |
| `include-bundles = ["sales"]` | Only these [bundles](05-composition.md#bundles) |
| `python-http-client = "httpx"` | HTTPX instead of HTTPX2 |
| `unknown-fields = "keep"` | [Unknown fields](#defaults-and-unknown-fields) in Python models |
| `bindings = ["room_binding:BINDING"]` | [Typed socket sessions](websockets/05-sockets.md#configure-a-typescript-session) |

## One Python package

Install Pydantic 2, `httpx2` and `websockets`.

```python
from projects_client import ProjectsClient


async def watch(base_url: str) -> None:
    async with ProjectsClient(base_url) as api:
        project = await api.projects.get(project_id=1)
        async for event in api.projects.events(project_id=project.id):
            print(event.sequence)
        await api.projects.cancel(project_id=project.id)
```

```python
api = ProjectsClient(base_url, http_client=pool, timeout_seconds=10.0)
await api.projects.get(project_id=1)
await api.projects.get(project_id=1, timeout_seconds=120.0)
```

Downloads stream: `async with api.files.download() as response`, then
`response.aiter_bytes()`. You close an injected `http_client` yourself.

Rotate credentials with async callbacks:

```python
from projects_client import ClientAuth

auth = ClientAuth(get_credentials=read_headers, on_credentials_expired=renew_session)
async with ProjectsClient(base_url, http_client=http, auth=auth) as api:
    project = await api.projects.get(project_id=1)
```

`read_headers` returns headers. `renew_session` may call HTTP methods on `api`.
A nested 401 reaches the callback without another refresh. Return `False` to decline.

### Defaults and unknown fields

Omitted fields take their default and are not sent.

```python
settings = Settings(title="Home")
settings.retries  # 3
await api.settings.save(body=settings)  # {"title": "Home"}

settings.tags = ["new"]  # append() on an unset default is not sent
await api.settings.save(body=settings)  # {"title": "Home", "tags": ["new"]}
```

`unknown-fields = "keep"` keeps undeclared fields unless the schema forbids them:

```python
settings = Settings.model_validate({"title": "Home", "future": 1})
settings.model_dump(exclude_unset=True)  # "ignore" drops "future"
```

## One TypeScript package

```console
pnpm --dir clients/web install
pnpm --dir clients/web build
```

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

Parameters and fields are camelCase: `body: { paymentKind: "bank", bankId: 42 }`. Tag values,
dictionary keys and wire names stay unchanged. See the
[TypeScript client](26-typescript-client.md).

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

Calls connect on first use. A
[session](websockets/01-methods-and-namespaces.md#session-connections) connects explicitly:

```python
async with api.terminal.connect(reconnect=True) as terminal:
    await terminal.write(data="ls\n")
```

```ts
await using terminal = await api.terminal.connect({ signal, reconnect: true });
await terminal.write({ data: "ls\n" });
```

Pass path variables of a [router's WebSocket](20-routers.md#give-a-router-its-own-websocket)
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

Get a [socket](websockets/05-sockets.md) URL for another library. You own that connection.

```python
url = api.browser.rfb_url(browser_id=4)
```

```ts
const url = api.browser.rfbUrl({ browserId: 4 });
```

## Names

`Router(namespace="projects")` and `get_by_id` become `api.projects.get_by_id()` and
`api.projects.getById()`. Override names on the target:

```toml
[codegen.targets.web.operation-names]
"http:projects.get" = "projects.byId"

[codegen.targets.web.model-names]
Task = "TaskModel"
```

## Errors in clients

```python
from projects_client import ApiError, ProjectsGetErrors, ProjectMissingError

try:
    await api.projects.get(project_id=0)
except ProjectsGetErrors as error:
    if isinstance(error, ProjectMissingError):
        print(error.problem.detail)
    else:
        raise
except ApiError as error:
    print(error.code, error.status, error.issues)
```

`ProjectsGetErrors` groups the exceptions declared for `projects.get`, including gate
failures. An empty tuple catches nothing. Use `ProjectsEventsErrors` around the entire
SSE loop and `ProjectsCancelErrors` for the WebSocket call.

| Error | Meaning |
| --- | --- |
| `ApiError` | Base of every error below |
| `ProblemError` | Valid problem response or event |
| `HttpError` | Other HTTP failure |
| `ProtocolError` | Unexpected response format |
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

Generate a client from another service's contracts by omitting `app`:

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

Previous: [5. Composition](05-composition.md) · [Docs](README.md) · Next: [7. Error checking](07-error-checking.md)
