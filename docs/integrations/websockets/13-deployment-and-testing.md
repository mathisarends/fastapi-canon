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
[drain](03-connections-and-lifecycle.md#draining-connections) earlier, for example with
a pre-stop request from your deployment:

```python
from fastapi_canon import Inject, Router
from fastapi_canon.websockets import Drain

router = Router(prefix="/internal")


@router.post("/drain")  # Protect this with your deployment authentication.
async def prepare_stop(drain: Inject[Drain]) -> None:
    await drain.drain(timeout_seconds=30)
```

Add the router to a `Feature`. The drain covers every WebSocket, `@router.socket(path)`
and `@router.stream(path)` in the `Composition`.

Wait for the response before you send the termination signal.
`--timeout-graceful-shutdown` does not replace this step.

## In-memory testing and directional faults

### Test the application

Pass the composed app to `WebSocketTestClient`. Calls run through the real
routes, including authentication, middleware and Dishka scopes:

```python
from fastapi import FastAPI
from fastapi_canon import Composition, Feature, Router
from fastapi_canon.websockets.testing import WebSocketTestClient

system = Router(namespace="system")


@system.ws.method()
async def ping() -> str:
    return "pong"


feature = Feature(name="system", routers=[system])
app = Composition(features=[feature]).build(FastAPI())


async def check_ping() -> None:
    async with WebSocketTestClient(app, "/ws") as websocket:
        assert await websocket.request("system.ping") == "pong"
```

A refused handshake raises `HandshakeRejected` with `status_code` and `problem`.

Open a message stream with `stream()`. Use the async HTTP client, which shares the
event loop with the socket:

```python
from fastapi_canon.testing import running
from fastapi_canon.websockets.testing import MessageStream
from httpx import ASGITransport, AsyncClient


async def read_update(stream: MessageStream) -> object:
    return await stream.next(timeout_seconds=5)


async def check_home() -> None:
    async with running(app), WebSocketTestClient(app, "/ws") as websocket:
        async with websocket.stream("home.watch", {"room": "kitchen"}) as home:
            snapshot = await read_update(home)
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                await client.post("/lamps/kitchen/on")
            assert await read_update(home) != snapshot
```

`running(app)` runs startup and shutdown code. Each message stream receives only its own
messages, and leaving its block cancels it and waits for the server's cleanup.

| Message stream | `next()` |
| --- | --- |
| Sends a message | Returns the payload |
| Completes | Raises `StreamCompleted`. `async for` ends. |
| Fails with a declared error | Raises `CallFailed` with `problem` |
| Loses the connection | Raises `SocketClosed` |

Test binary streams with `next_frame()` and `send_frame()`, and sockets with
`next_message()` and `send_message()`. These tests do not cover the network
or a browser.

### Simulate failures

`SocketFaults` controls one direction of an in-memory socket:

```python
from fastapi_canon.websockets.testing import InMemorySocket, SocketFaults

socket = InMemorySocket(
    "/ws",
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
from tasks_client import TasksClient, WebSocketOptions

from fastapi_canon.websockets.testing import (
    HandshakeRejected,
    InMemoryClientSocket,
    InMemorySocketFactory,
)


def configure(socket, attempt):
    socket.server_to_client.hold()


async with InMemorySocketFactory(app, configure=configure) as factory:
    factory.reject_next(status=503, reason="temporary outage")
    try:
        await factory("ws://test/ws")
    except HandshakeRejected as error:
        assert error.status_code == 503

    probe: InMemoryClientSocket = await factory("ws://test/ws")
    await probe.close()

    options = WebSocketOptions(socket_factory=factory)
    async with TasksClient("http://test", websocket=options) as client:
        # Start a call, await the controller's held event, then release its answer.
        ...
```

`reject_next(close_code=1008, reason="policy")` rejects with a close code instead.
`factory.attempts` counts all attempts, and `factory.sockets` lists the accepted
connections.

## Measure request throughput

```console
uv run --locked python scripts/websockets/bench_calls.py
uv run --locked python scripts/websockets/bench_sockets.py
```

Both run in memory, without an ASGI server or network. Compare results only on the
same idle machine. Add `--profile` to the first one to see the slowest functions.

[Back to documentation](../../04-websockets.md)
