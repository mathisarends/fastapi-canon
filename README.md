# fastapi-canon

[![PyPI version](https://img.shields.io/pypi/v/fastapi-canon?style=for-the-badge&logo=pypi&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![Python versions](https://img.shields.io/pypi/pyversions/fastapi-canon?style=for-the-badge&logo=python&logoColor=white&color=3776AB)](https://pypi.org/project/fastapi-canon/)
[![CI status](https://img.shields.io/github/actions/workflow/status/mathisarends/fastapi-canon/ci.yml?branch=main&style=for-the-badge&logo=githubactions&logoColor=white&label=CI)](https://github.com/mathisarends/fastapi-canon/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=for-the-badge)](https://github.com/mathisarends/fastapi-canon/blob/main/LICENSE)

**Build FastAPI applications that stay simple as they grow.**

Organize your application into features with first-class support for dependency injection,
WebSockets and Server-Sent Events (SSE). Share services and access rules across transports,
generate typed Python and TypeScript SDKs, and catch client drift in CI.

[Quickstart](https://github.com/mathisarends/fastapi-canon/blob/main/docs/01-quickstart.md) ·
[Documentation](https://github.com/mathisarends/fastapi-canon/blob/main/docs/README.md) ·
[Examples](https://github.com/mathisarends/fastapi-canon/blob/main/examples/README.md)

```console
uv add "fastapi-canon~=0.52.0"
uv add --dev "fastapi-canon[codegen]~=0.52.0"
```

## Build your API

Declare [WebSocket methods](https://github.com/mathisarends/fastapi-canon/blob/main/docs/04-websockets.md),
[SSE streams](https://github.com/mathisarends/fastapi-canon/blob/main/docs/03-streaming.md)
and HTTP routes on one router. `Inject` gives each of them the same service.

```python
from collections.abc import AsyncIterator

from fastapi.sse import EventSourceResponse
from fastapi_canon import Inject, Router, public

router = Router(prefix="/jobs", namespace="jobs", requires=public)


@router.ws.method()
async def start(scene: str, renders: Inject[RenderService]) -> Job:
    return await renders.start(scene)


@router.get("/{job_id}/progress", response_class=EventSourceResponse)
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

Group the router and its provider in a [feature](https://github.com/mathisarends/fastapi-canon/blob/main/docs/05-composition.md).
Canon checks dependencies, scopes and route conflicts before the app starts.

```python
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, WebSocket


class RenderProvider(Provider):
    renders = provide(RenderService, scope=Scope.APP)


jobs = Feature(name="jobs", routers=[router], providers=[RenderProvider])
app = Composition(features=[jobs], websocket=WebSocket(requires=public)).build(
    FastAPI()
)
```

`build()` also accepts an existing FastAPI app. Its routes and `Depends` keep working.

## Generate typed clients

[Configure both SDKs](https://github.com/mathisarends/fastapi-canon/blob/main/docs/06-codegen.md#configure)
in `fastapi-canon.toml`, then generate them from the same app.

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

**Catch client drift in CI.** When the generated SDKs fall out of sync with your API,
this command shows the diff and exits with status 1.

```console
uv run fastapi-canon generate --check --diff
```

## Share access rules

A [gate](https://github.com/mathisarends/fastapi-canon/blob/main/docs/15-authentication.md)
decides who may call an operation. Here `signed_in` authenticates the caller and returns the `Account`.

```python
from fastapi_canon import gate


@gate(requires=signed_in)
def can_render(user: Inject[Account]) -> bool:
    return "render" in user.permissions


router = Router(prefix="/jobs", namespace="jobs", requires=can_render)
```

Declare a gate or `requires=public` for each operation. Set handshake access separately on `WebSocket`.

## Handle errors consistently

Raise a plain exception and [declare](https://github.com/mathisarends/fastapi-canon/blob/main/docs/02-errors.md)
what clients see. Canon documents the 404 in OpenAPI and returns
[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) Problem Details.

```python
from fastapi_canon import Error

job_missing = Error(error=JobMissing, status=404, code="job_missing")


@router.get("/{job_id}/result", raises=[job_missing])
async def result(job_id: int, renders: Inject[RenderService]) -> RenderResult:
    return await renders.result(job_id)
```

## Explore more

[Background jobs](https://github.com/mathisarends/fastapi-canon/blob/main/docs/13-background.md) ·
[Database and migrations](https://github.com/mathisarends/fastapi-canon/blob/main/docs/09-database.md) ·
[OpenTelemetry](https://github.com/mathisarends/fastapi-canon/blob/main/docs/10-observability.md) ·
[MCP tools](https://github.com/mathisarends/fastapi-canon/blob/main/docs/12-mcp.md) ·
[WebRTC](https://github.com/mathisarends/fastapi-canon/blob/main/docs/11-webrtc.md) ·
[File transfers](https://github.com/mathisarends/fastapi-canon/blob/main/docs/08-file-transfers.md)

[Compatibility](https://github.com/mathisarends/fastapi-canon/blob/main/docs/25-compatibility.md) ·
[Upgrading](https://github.com/mathisarends/fastapi-canon/blob/main/docs/24-upgrading.md) ·
[Changelog](https://github.com/mathisarends/fastapi-canon/blob/main/CHANGELOG.md)
