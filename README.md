# fastapi-canon

[![PyPI version](https://img.shields.io/pypi/v/fastapi-canon?style=for-the-badge&logo=pypi&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![Python versions](https://img.shields.io/pypi/pyversions/fastapi-canon?style=for-the-badge&logo=python&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![CI status](https://img.shields.io/github/actions/workflow/status/mathisarends/fastapi-canon/ci.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/mathisarends/fastapi-canon/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge)](https://github.com/mathisarends/fastapi-canon/blob/main/LICENSE)

**Build FastAPI applications that stay simple as they grow.**

Organize your application into features. Share services, access rules and typed errors
across HTTP, WebSockets and Server-Sent Events (SSE).

Generate Python and TypeScript SDKs from your app. Catch undeclared errors, broken
dependencies, imports across feature boundaries and outdated clients in CI.

[Quickstart](https://github.com/mathisarends/fastapi-canon/blob/main/docs/quickstart.md) ·
[Concepts](https://github.com/mathisarends/fastapi-canon/blob/main/docs/concepts.md) ·
[Changelog](https://github.com/mathisarends/fastapi-canon/blob/main/CHANGELOG.md)

```console
uv add "fastapi-canon[server]~=0.56.0"
uv add --dev "fastapi-canon[codegen]"
```

## Build your API

Declare WebSocket methods, SSE streams and HTTP routes on one router.
`Inject` gives each of them the same service.

```python
from collections.abc import AsyncIterator

from fastapi_canon import Inject, Router

router = Router(prefix="/jobs", namespace="jobs")


@router.ws.method()
async def start(scene: str, renders: Inject[RenderService]) -> Job:
    return await renders.start(scene)


@router.sse.get("/{job_id}/progress")
async def progress(
    job_id: int, renders: Inject[RenderService]
) -> AsyncIterator[Progress]:
    async for update in renders.watch(job_id):
        yield update


@router.get("/{job_id}/result")
async def result(job_id: int, renders: Inject[RenderService]) -> RenderResult:
    return await renders.result(job_id)
```

## Compose your application

Group the router and its provider in a feature.
Canon checks dependencies, scopes and route conflicts before the app starts.

```python
from dishka import Provider, Scope, provide

from fastapi_canon import Application, Feature


class RenderProvider(Provider):
    renders = provide(RenderService, scope=Scope.APP)


feature = Feature(name="jobs", routers=[router], providers=[RenderProvider])
app = Application(name="renders", features=[feature])
```

```console
uv run fastapi-canon serve --app app:app
```

`app.build(existing)` installs the features into your FastAPI app. Its routes and
`Depends` keep working.

## Generate typed clients

Configure both SDKs in `fastapi-canon.toml`, then generate them from the same app.

<details>
<summary>Show SDK configuration for <code>app.py</code></summary>

```toml
[codegen]
version = 2
app = "app:app"

[codegen.targets.python]
language = "python"
output = "clients/python"
package = "render_sdk"
client-name = "RenderClient"

[codegen.targets.web]
language = "typescript"
output = "clients/web"
package-name = "@example/render"
```

</details>

```console
uv run fastapi-canon generate
```

**Python**

```python
import asyncio

from render_sdk import RenderClient


async def render_scene(scene: str) -> None:
    async with RenderClient("http://localhost:8000") as render:
        job = await render.jobs.start(scene=scene)

        async for update in render.jobs.progress(job_id=job.id):
            print(f"{update.percent}%")

        result = await render.jobs.result(job_id=job.id)
        print(result.url)


asyncio.run(render_scene("sunrise"))
```

**TypeScript**

```ts
import { createClient } from "@example/render";

await using render = createClient({ baseUrl: "http://localhost:8000" });
const job = await render.jobs.start({ scene: "sunrise" });

for await (const update of render.jobs.progress({ jobId: job.id })) {
  console.log(`${update.percent}%`);
}

const result = await render.jobs.result({ jobId: job.id });
console.log(result.url);
```

## Share access rules

A gate decides who may call an operation.
Here `signed_in` authenticates the caller and returns the `Account`.

```python
from fastapi_canon import gate


@gate(requires=signed_in)
def can_render(user: Inject[Account]) -> bool:
    return "render" in user.permissions


router = Router(prefix="/jobs", namespace="jobs", requires=can_render)
```

`requires=` applies the gate to every operation of the router.

## Handle errors consistently

Raise a plain exception and declare what clients see.
Canon documents the 404 in OpenAPI and returns
[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem Details.

```python
from fastapi_canon.error import NotFound

job_missing = NotFound(JobMissing)


@router.get("/{job_id}/result", raises=[job_missing])
async def result(job_id: int, renders: Inject[RenderService]) -> RenderResult:
    return await renders.result(job_id)
```

## Catch mistakes before deployment

Omit `raises=[job_missing]` and Canon traces the undeclared exception to the service.

```console
$ uv run fastapi-canon check errors . --fail-on warning
app.py:11: CAN002 [app.result] app.JobMissing: no Error mapping in raises or the application catalog
  app.result -> app.RenderService.result
```

Run `uv run fastapi-canon explain CAN002` for an example and a fix.

Configure checks in `fastapi-canon.toml`.

```toml
[checks.structure]
select = ["architecture", "naming"]

[checks.errors]
roots = ["."]
fail-on = "warning"

[checks.composition]
app = "app:app"
```

| Command | What it checks |
| --- | --- |
| `check structure` | Opt-in import and naming rules |
| `check errors` | Exceptions missing from operation declarations |
| `check composition` | Dependencies, scopes and route conflicts |
| `generate --check --diff` | Outdated SDKs |

Run both steps in CI.

```console
uv run fastapi-canon check
uv run fastapi-canon generate --check --diff
```

`check --static` runs structure and error checks without importing your app.

## Stream live video

The WebRTC preview inherits `can_render` from the jobs router.
Canon handles signaling. Media flows between peers.

```python
from fastapi_canon.integrations.webrtc import Peer, Send, WebRTC


@router.webrtc("/{job_id}/preview", video=Send())
async def preview(job_id: int, renders: Inject[RenderService]) -> AsyncIterator[Peer]:
    async with renders.subscribe(job_id) as peer:
        yield peer
```

Enable `WebRTC()` as shown below, then regenerate the TypeScript client.

```ts
const session = await render.jobs.preview({ jobId: job.id });
video.srcObject = session.stream;
stopButton.onclick = () => void session.close();
```

## Add integrations

Install `fastapi-canon[logging]` for structured logging.

```python
from fastapi_canon.integrations.logging import Logging

app = Application(
    name="renders", features=[feature], integrations=[Logging(), WebRTC()]
)
```

| Integration | What you can do |
| --- | --- |
| Logging | Correlate JSON logs by request and WebSocket connection ID, with secrets masked |
| OpenTelemetry | Trace requests across services |
| Database | Manage request transactions with SQLAlchemy or SQLModel |
| MCP | Expose tools through the Model Context Protocol |
| Settings | Validate configuration and generate a dotenv template |

## Explore more

- `fastapi-canon worker` runs background jobs with shared services.
- `fastapi-canon contracts export` exports OpenAPI and OpenRPC independently of SDK generation.

[Reference service](https://github.com/mathisarends/fastapi-canon/blob/main/scripts/reference-service/README.md) ·
[Concepts](https://github.com/mathisarends/fastapi-canon/blob/main/docs/concepts.md)
