# fastapi-canon

[![PyPI](https://img.shields.io/pypi/v/fastapi-canon?color=blue)](https://pypi.org/project/fastapi-canon/)
[![Python](https://img.shields.io/pypi/pyversions/fastapi-canon)](https://pypi.org/project/fastapi-canon/)
[![CI](https://github.com/mathisarends/fastapi-canon/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/mathisarends/fastapi-canon/actions/workflows/ci.yml)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2)](https://mypy-lang.org/)
[![License](https://img.shields.io/pypi/l/fastapi-canon)](LICENSE)

Generate typed Python and TypeScript clients for HTTP, server-sent events
and WebSocket RPC from one FastAPI app.

**Plain FastAPI** needs a WebSocket message format, dispatch and error handling.

```python
@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket.accept()
    while True:
        message = await websocket.receive_json()
        if message.get("method") != "tasks.complete":
            await websocket.send_json({"id": message.get("id"), "error": "unknown"})
            continue
        try:
            task = await service.complete(int(message["params"]["task_id"]))
            await websocket.send_json(
                {"id": message["id"], "result": task.model_dump()}
            )
        except TaskMissing:
            await websocket.send_json({"id": message["id"], "error": "not found"})
```

**Canon** derives the RPC contract from the method and its declared error.

The [new channel name](docs/24-upgrading.md#websocket-channels-unreleased)
is unreleased. In 0.36.0 use `RpcChannel`.

```python
from fastapi_canon.integrations.websockets import WebSocketChannel

tasks = WebSocketChannel(namespace="tasks")


@tasks.method(raises=[task_missing])
async def complete(task_id: int, service: Inject[TaskService]) -> Task:
    return await service.complete(task_id)


router.include_channel(tasks, path="/ws")
```

Both [generated clients](docs/06-codegen.md) expose `tasks.complete`.

```python
task = await client.tasks.complete(task_id=1)
```

```ts
const task = await client.tasks.complete({ task_id: 1 });
```

## Installation

```console
uv add fastapi-canon
```

Python 3.12–3.15. For the [quickstart](docs/01-quickstart.md), install
`fastapi-canon[sse,websockets]` and add `fastapi-canon[codegen]` for development.

[Guides](docs/README.md) · [Examples](examples/README.md) ·
[Compatibility](docs/25-compatibility.md) · [Upgrading](docs/24-upgrading.md) ·
[Changelog](CHANGELOG.md)
