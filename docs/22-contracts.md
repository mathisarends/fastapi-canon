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

If both exist, `fastapi-canon.toml` wins by default and Canon warns.

`--app` overrides it. The target is an `Application`, a FastAPI instance or a synchronous
factory without arguments. Loading imports your module but never starts the lifespan.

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
from fastapi_canon import Application, Feature, Router, export_contracts
from fastapi_canon.contracts import ContractSelection

control = Router(namespace="browser")


@control.ws.method()
async def ping() -> str:
    return "pong"


browser_tunnel = Feature(name="browser_tunnel", routers=[control])
app = Application(features=(browser_tunnel,)).build()
contracts = export_contracts(
    app,
    kinds=("openrpc",),
    selection=ContractSelection(features=(browser_tunnel,)),
)
```

Select features by name with `ContractSelection(features=("browser_tunnel",))`, or paths:

```python
selection = ContractSelection(paths=("/api/projects/{project_id}/ws",))
```

## Export without runtime secrets

Building the app resolves [credential names](15-authentication.md#read-a-cookie-or-api-key).
Keep them separate from secrets:

```python
from dataclasses import dataclass

from dishka import Provider, Scope, provide
from fastapi_canon import CookieAuth, ref


@dataclass(frozen=True)
class Names:
    cookie: str = "sid"


session = CookieAuth(ref(Names).cookie)


class AuthenticationProvider(Provider):
    @provide(scope=Scope.APP)
    def names(self) -> Names:
        return Names()

    @provide(scope=Scope.APP)
    def settings(self) -> JwtSettings:
        return JwtSettings()
```

Give `Database(url=...)` a default URL without credentials.

## Typed IDs

```python
from dataclasses import dataclass
from typing import NewType

from fastapi_canon import Router

tasks = Router(namespace="tasks")
TaskId = NewType("TaskId", int)


@dataclass(frozen=True, slots=True)
class Task:
    id: TaskId


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: list[T]


@tasks.get("/recent")
async def recent() -> Page[Task]:
    return Page([Task(TaskId(42))])


@tasks.ws.method()
async def select(task_id: TaskId) -> TaskId:
    return task_id
```

```json
{"type": "integer", "x-canon-brand": "TaskId"}
```

Reuse one `NewType` over `int`, `str` or `UUID` per ID. Give distinct IDs unique names.

| Transport | Typed positions |
| --- | --- |
| HTTP | Parameters, JSON bodies and results |
| WebSocket | Method parameters and results, stream inputs and payloads, typed socket messages, path and query inputs |
| Both | Pydantic and dataclass fields, optional values, array elements and dictionary values |

Live generation warns about dictionary keys, unions that collapse to one schema and
custom wire types that change the scalar. Use separate ID fields.
For fixed tuples in WebSocket results and streams, name the tuple with
`type Pair = tuple[TaskId, TaskId]`. TypeScript generation warns about inline tuples.

## WebRTC messages

`webrtc.json` describes [WebRTC sessions](11-webrtc.md) from the server peer's perspective.
Use each session's `parameters`, `query` and `errors` for signaling.

```json
{
  "sessions": [{
    "name": "trackers.talk",
    "feature": "trackers",
    "path": "/trackers/talk",
    "offerer": "browser",
    "renegotiation": true,
    "audio": "recvonly",
    "video": "sendonly",
    "parameters": {},
    "query": {},
    "errors": [],
    "connectionTimeoutMs": 10000,
    "subprotocol": "canon.webrtc.v1"
  }]
}
```

The generated browser requests `canon.webrtc.v1` to receive declared setup errors by close frame.
Other clients receive HTTP Problem Details before acceptance.

| Message | Sender | Content |
| --- | --- | --- |
| `session` | Server, first | `iceServers`, `offerer`, `audio`, `video`, `renegotiation` (defaults to false) |
| `offer`, `answer` | Both | `sdp` |
| `candidate` | Both | The fields of `RTCIceCandidate.toJSON()` |
| `ice_complete` | Both | Ends gathering. A late end from the previous round before new candidates is ignored. |
| `state` | Server | The peer's connection state |

Keep the same offerer. Send each offer before its candidates. Early answerer
candidates wait for the answer. Setup and recovery deadlines survive new rounds.

| Code | Reason |
| --- | --- |
| 1000, 1001 | Normal end or shutdown, including the upstream reason |
| 1002 | Malformed or out-of-order message |
| 1003 | Binary frame |
| 1008 | Expired credentials, or more than 256 ICE messages per side per round |
| 1009 | Browser frame over 128 KiB |
| 1011 | Peer failure |
| 1013 | Connection timeout |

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
