# 22. Contract export

| File | Contains |
| --- | --- |
| `openapi.json` | HTTP and SSE |
| `openrpc.json` | WebSocket methods, message streams, binary streams and sockets |
| `webrtc.json` | WebRTC sessions |

## CLI

```console
fastapi-canon contracts export --app backend.application:create_app --output-dir contracts
fastapi-canon contracts export --app backend.application:create_app --output-dir contracts --check --diff
fastapi-canon contracts export --app backend.application:app --kind openapi --output-dir contracts
```

Install `fastapi-canon[codegen]`. `--check` exits 1 on drift. Errors exit 2.

| Option | Effect |
| --- | --- |
| `--kind openapi` | Export only this document. Repeatable. |
| `--base-url` | Set the public WebSocket origin |
| `--check` | Write nothing and exit 1 on drift |
| `--diff` | Like `--check`, and print the differences |

### Application target rules

Set the app once in `fastapi-canon.toml` or `[tool.fastapi-canon]`:

```toml
app = "backend.application:create_app"
```

`--app` overrides it. The target is a FastAPI instance or a synchronous factory without
arguments. Loading imports your module but never starts the lifespan.

## Python API

```python
from fastapi_canon import export_contracts
from fastapi_canon.contracts import Contracts

app = create_app()
contracts: Contracts = export_contracts(app)

openapi = contracts.openapi
openrpc = contracts.openrpc
```

A document is `None` when the app has no such routes. `contracts.documents` maps every kind to
its JSON.

### Export an installed feature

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

Select [bundles](05-composition.md#bundles) with `ContractSelection(bundles=("sales",))` or paths:

```python
selection = ContractSelection(paths=("/api/projects/{project_id}/ws",))
```

## Export without runtime secrets

Export imports your modules but never runs providers. Load settings in one:

```python
from dishka import Provider, Scope, provide


class AuthenticationProvider(Provider):
    @provide(scope=Scope.APP)
    def settings(self) -> JwtSettings:
        return JwtSettings()
```

`Database(url=...)` parses its URL immediately, so give that setting a default without
credentials.

## HTTP IDs

```python
from typing import NewType

from fastapi_canon import Router

tasks = Router(namespace="tasks")
TaskId = NewType("TaskId", int)
type TaskIds = list[TaskId]


@tasks.get("/recent")
async def recent() -> TaskIds:
    return [TaskId(42)]
```

```json
{"type": "array", "items": {"type": "integer", "x-canon-brand": "TaskId"}}
```

Use unique names for `NewType` declarations over `int`, `str` or `UUID`. Canon preserves them
on HTTP parameters, JSON bodies and results, including Pydantic fields, optional values,
array elements and dictionary values. Give each field one ID type. Unions that collapse
to one scalar lose their distinction.

## Client generation

[Generate an SDK](06-codegen.md), or run your own HTTP generator as a target:

```toml
[codegen.targets.http]
generator = "external"
generate-command = ["pnpm", "--dir", "frontend", "run", "api:generate"]
check-command = ["pnpm", "--dir", "frontend", "run", "api:check"]
```

### Write a generator

Register it under the `fastapi_canon.generators` entry-point group:

```python
from functools import partial

from fastapi_canon.codegen import Generator, Rendering, TargetConfig


class MarkdownGenerator(Generator):
    contract = "openapi"
    settings = {"markdown": frozenset()}

    def render(self, target: TargetConfig, document, contracts) -> Rendering:
        files = {"api.md": to_markdown(document)}
        return Rendering(files=files, write=partial(write_files, target.output, files))
```

`write(check=True)` returns changed paths without writing them.
