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
uv add "fastapi-canon~=0.47.0"
uv add --dev "fastapi-canon[codegen]~=0.47.0"
```

## Build your API

Start a render over a [WebSocket](https://github.com/mathisarends/fastapi-canon/blob/main/docs/04-websockets.md),
follow its progress over [SSE](https://github.com/mathisarends/fastapi-canon/blob/main/docs/03-streaming.md),
then fetch the result over HTTP. All three operations use your existing `RenderService` and Pydantic models.

```python
from collections.abc import AsyncIterator

from fastapi.sse import EventSourceResponse
from fastapi_canon import Inject, Router

router = Router(prefix="/jobs", namespace="jobs")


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
from fastapi_canon import Composition, Feature


class RenderProvider(Provider):
    renders = provide(RenderService, scope=Scope.APP)


jobs = Feature(name="jobs", routers=[router], providers=[RenderProvider])
app = Composition(features=[jobs]).build(FastAPI())
```

You can also pass your existing FastAPI app to `build()`. Its routes and `Depends` keep working.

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

If your [authentication dependency](https://github.com/mathisarends/fastapi-canon/blob/main/docs/15-authentication.md)
`signed_in` returns an `Account`, use it to check the `render` permission across the router.

```python
from fastapi_canon import gate


@gate(requires=signed_in)
def can_render(user: Inject[Account]) -> bool:
    return "render" in user.permissions


router = Router(prefix="/jobs", namespace="jobs", requires=can_render)
```

The gate runs on every WebSocket call, progress subscription and result request.

## Handle errors consistently

If your service raises `JobMissing`, [declare it](https://github.com/mathisarends/fastapi-canon/blob/main/docs/02-errors.md)
on the result endpoint. Canon documents the 404 in OpenAPI and returns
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
