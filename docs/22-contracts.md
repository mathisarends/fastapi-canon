# 22. Contract export

HTTP and SSE become
`openapi.json`. JSON-RPC, binary streams and sockets become `openrpc.json`.
WebRTC sessions become `webrtc.json`. Read `contracts.documents["webrtc"]["sessions"]`
for qualified names, mounted paths, path and query inputs, the setup timeout, the offerer and media directions. ICE servers
and credentials arrive only when the viewer connects.

## Python API

```python
from fastapi_canon import export_contracts
from fastapi_canon.contracts import Contracts

app = create_app()
contracts: Contracts = export_contracts(app)

openapi = contracts.openapi
openrpc = contracts.openrpc
```

A document is `None` when the app has no such routes. `contracts.documents` maps
every exported kind to its JSON document.

`openapi.json` is OpenAPI 3.1.0 while the document uses only 3.1 fields. A 3.2 field
makes it 3.2.0, for example the `itemSchema` of an SSE or JSON Lines stream or a
tag `summary`.

| Option | Use |
| --- | --- |
| `kinds=("openapi",)` | Export only the named documents. |
| `base_url="https://api.example.com"` | Publish a fixed origin for WebSocket URLs instead of `{baseUrl}`. HTTP origins become WS origins. Include a prefix that your proxy strips. |
| `selection=ContractSelection(...)` | Export part of the app. |

### Export an installed feature

Pass the same `Feature` object that the application installed:

```python
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Router, export_contracts
from fastapi_canon.contracts import ContractSelection

control = Router(namespace="browser")


@control.ws.method()
async def ping() -> str:
    return "pong"


browser_tunnel = Feature(name="browser_tunnel", routers=[control])
app = Composition(features=(browser_tunnel,)).build(FastAPI())
contracts = export_contracts(
    app,
    kinds=("openrpc",),
    selection=ContractSelection(features=(browser_tunnel,)),
)
```

Pass `ContractSelection(bundles=(sales,))` to select an installed
[bundle](05-composition.md#bundles). An unambiguous name such as
`bundles=("sales",)` also works. Combine `bundles` and `features` to include
routes from either selection.

Or select exact path templates:

```python
selection = ContractSelection(paths=("/api/projects/{project_id}/ws",))
```

`paths` narrows the selection. Empty, duplicate or
unmatched entries fail. You cannot select a single WebSocket method, because a connection
keeps all its methods.

A mounted subapplication has its own OpenAPI document, so export it directly. Its
WebSocket paths are part of the parent's OpenRPC document.

## CLI

```console
fastapi-canon contracts export --app backend.application:create_app --output-dir contracts
fastapi-canon contracts export --app backend.application:create_app --output-dir contracts --check --diff
fastapi-canon contracts export --app backend.application:app --kind openapi --output-dir contracts
```

### Application target rules

Set `app = "backend.application:create_app"` at the top of `fastapi-canon.toml`
or in `[tool.fastapi-canon]`. Use `--config` to select a file.
Inspect, export, generation and composition checks read `codegen.app` only
when the project `app` is absent.

`--app` overrides the setting for one project. It takes a FastAPI instance
or a synchronous factory without arguments.
Dotted attributes such as `backend.application:bootstrap.app` work too. Loading
imports your module but never starts the lifespan.

| Option | Effect |
| --- | --- |
| `--kind openapi` | Export only this document. Repeatable. Fails if the app has no such routes. |
| `--base-url` | Set the public WebSocket origin. |
| `--check` | Write nothing and exit with 1 on drift. |
| `--diff` | Like `--check`, and print the differences. |

Configuration and export errors exit with 2. An export removes a selected document
whose last route is gone and leaves other files alone. The CLI needs
`fastapi-canon[codegen]`.

## Router colocation

```python
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Router

tunnel = Router(
    prefix="/projects/{projectId}/browser-tunnel/sessions/{sessionId}",
    include=[control_routes, screencast_routes, frames_routes],
)

app = Composition(
    prefix="/api/v1",
    features=[Feature(name="tunnel", routers=[tunnel])],
).build(FastAPI(title="Backend Browser Tunnel"))
```

The export contains the complete paths, including nested prefixes. `projectId` and
`sessionId` stay variables that clients pass when they connect.

WebSocket connection and operation names must be unique within an export. To serve one
connection under two paths, give each its own names or select one path. Native
`@router.websocket` routes are not exported.

## Export without runtime secrets

Export never runs routes, providers or lifespans, but it does import your modules.
Load settings in a provider so that importing needs no secrets:

```python
from dishka import Provider, Scope, provide


class AuthenticationProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> JwtSettings:
        return JwtSettings()
```

- Put the factory in a module without side effects, such as
  `backend.application:create_app`.
- Export with the same features and error types as the deployed app.
- Do not use placeholder secrets or disable authentication for the export.
- `Database(url=...)` parses its URL when you construct it, so the factory needs
  one. Give that setting a default without credentials, such as
  `postgresql://localhost/app`. Export never connects.

## Client generation

[Generate an app SDK](06-codegen.md) to use HTTP, SSE and WebSockets from one client.
The version-2 workflow exports the whole app. Set `include-tags` on an
`app-sdk` target to filter HTTP and SSE methods in that client only.

To keep your own HTTP generator, point it at `contracts/openapi.json` and
add an external target to `fastapi-canon.toml`.

```toml
[codegen.targets.http]
generator = "external"
generate-command = ["pnpm", "--dir", "frontend", "run", "api:generate"]
check-command = ["pnpm", "--dir", "frontend", "run", "api:check"]
```

Commands run without a shell. The external tool owns its output.
For a Python plugin, implement `Generator` from `fastapi_canon.codegen.generators`.
Register it under the `fastapi_canon.generators` entry-point group.

- Set `contract` to the document kind and `settings` to the allowed keys by language.
- In `render(target, document, contracts)`, read the `TargetConfig` and return
  `Rendering(files=files, write=write)`. Key `files` by relative output path.
- Have `write(check=True)` report changed paths without modifying files.
  With `check=False`, apply the changes and return the paths.
