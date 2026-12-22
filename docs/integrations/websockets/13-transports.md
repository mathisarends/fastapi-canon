# Deployment and testing

## Message size and transport buffering

`Limits.max_message_bytes` (1 MiB) applies after the ASGI server has assembled a
message. Set the same limit on the server, so that it rejects large messages early:

```bash
uvicorn my_api:web --ws websockets --ws-max-size 1048576 --ws-max-queue 4
```

Choose the backend explicitly instead of `--ws auto`, because backends support
different options. In Uvicorn 0.35.0:

| Backend | `--ws-max-size` | `--ws-max-queue` |
| --- | --- | --- |
| `websockets` | Yes | Yes |
| `websockets-sansio` | Yes | No |
| `wsproto` | No | No |

Check the [Uvicorn settings](https://uvicorn.dev/settings/) for your version. Queued
messages multiply the memory use: four queued 1 MiB text messages can take about
16 MiB.

## Drain before stopping an ASGI server

Uvicorn closes connections before it runs the lifespan shutdown. Trigger the
[drain](03-connections-and-events.md#draining-connections) earlier, for example with
a pre-stop request from your deployment:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi_canon import Router, WebSocket
from fastapi_canon.websockets import RpcDrain

drain = RpcDrain()
router = Router()
tasks = WebSocket("/rpc", default_namespace="tasks", drain=drain)
router.include_websocket(tasks)


@asynccontextmanager
async def lifespan(web):
    yield
    await drain.drain(timeout_seconds=0)  # Final cleanup if pre-stop already drained.


web = FastAPI(lifespan=lifespan)
web.include_router(router)


@web.post("/internal/drain")  # Protect this with your deployment authentication.
async def prepare_stop():
    await drain.drain(timeout_seconds=30)
    return {"drained": True}
```

Wait for the response before you send the termination signal.
`--timeout-graceful-shutdown` does not replace this step.

## In-memory testing and directional faults

### Test the application

Pass the composed app to `RpcTestClient`. Calls run through the real
routes, including authentication, middleware and Dishka scopes:

```python
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, WebSocket
from fastapi_canon.websockets.testing import RpcTestClient

socket = WebSocket("/rpc", default_namespace="system")


@socket.method()
async def ping() -> str:
    return "pong"


feature = Feature(name="system", sockets=[socket])
app = Composition(features=[feature]).build(FastAPI())


async def check_ping() -> None:
    async with RpcTestClient(app, "/rpc") as rpc:
        assert await rpc.request("system.ping") == "pong"
```

A refused handshake raises `RpcTestHandshakeRejected` with `status_code` and `problem`.

Use `RpcTestStream` for binary streams. The test client also has `next_frame`,
`send_frame`, `next_message` and `send_message`.

To run startup and shutdown code, open the client inside
`async with app.router.lifespan_context(app):`. These tests do not cover the network
or a browser.

### Simulate failures

`SocketFaults` controls one direction of an in-memory socket:

```python
from fastapi_canon.websockets.testing import InMemorySocket, SocketFaults

socket = InMemorySocket(
    "/rpc",
    client_to_server=SocketFaults(drop_after=2, close_code=1011, reason="test drop"),
)
socket.server_to_client.hold()
```

| Fault | Effect |
| --- | --- |
| `drop_after=N` | Disconnects after N messages |
| `drop_when=function` | Disconnects before a message for which the function returns `True` |
| `close_code=`, `reason=` | Set the close of a drop. The default 1006 is an abrupt disconnect. |
| `delay=seconds` | Delays each message. Pass `sleep=` to control the time in tests. |
| `hold()`, `release()` | Keep messages back and deliver them later. Await `held.wait()` first. |
| `half_open=True` | Discards messages without closing |
| `block()`, `unblock()` | Simulate a slow receiver. Await `blocked.wait()` first. |

`InMemorySocketFactory` connects a generated Python client to your app. Its
`configure` callback sets the faults of each connection:

```python
from fastapi_canon.websockets.testing import (
    InMemorySocketFactory,
    RpcTestHandshakeRejected,
)


def configure(socket, attempt):
    socket.server_to_client.hold()


async with InMemorySocketFactory(app, configure=configure) as factory:
    factory.reject_next(status=503, reason="temporary outage")
    try:
        await factory("ws://test/rpc")
    except RpcTestHandshakeRejected as error:
        assert error.status_code == 503

    async with TasksClient.connect(socket_factory=factory) as client:
        # Start a call, await the controller's held event, then release its answer.
        ...
```

`reject_next(close_code=1008, reason="policy")` rejects with a close code instead.
`factory.attempts` counts all attempts, and `factory.sockets` lists the accepted
connections.

## Measure request throughput

```console
uv run --locked python scripts/websockets/bench_rpc.py
uv run --locked python scripts/websockets/bench_sockets.py
```

Both run in memory, without an ASGI server or network. Compare results only on the
same idle machine. Add `--profile` to the first one to see the slowest functions.

[Back to documentation](../../04-websockets.md)
