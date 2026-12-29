import asyncio
from collections.abc import AsyncIterator

from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    public,
)
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    SocketProtocol,
    TextSocket,
)


class Task(BaseModel):
    id: str
    title: str
    done: bool = False


class TaskList(BaseModel):
    tasks: list[Task]


class TaskUpdated(BaseModel):
    task: Task


class Tab(BaseModel):
    id: str
    url: str


class BrowserNotFoundError(Exception):
    pass


BROWSER_NOT_FOUND = Error(
    error=BrowserNotFoundError,
    status=404,
    code="browser_not_found",
    title="Unknown browser",
)


tasks = Router(
    namespace="tasks",
    websocket=WebSocket("/automation/ws", requires=public, name="production"),
)
# Declared for the contract; clients without a binding get a generic socket.
CDP = SocketProtocol(name="cdp", version="1.3")

tabs = Router(
    namespace="browser.tabs",
    websocket=WebSocket("/browser/ws", requires=public, name="browser"),
)
screencast = Router(
    namespace="browser.screencast",
    websocket=WebSocket(
        "/browser/stream",
        requires=public,
        name="streaming",
        subprotocol="fastapi_canon.integrations.websockets.jsonrpc",
    ),
)

_tasks: dict[str, Task] = {}
_subscribers: set[asyncio.Queue[Task]] = set()


@tasks.ws.method(requires=public, name="list", summary="List all tasks.")
async def list_tasks() -> TaskList:
    return TaskList(tasks=list(_tasks.values()))


@tasks.ws.method(requires=public, summary="Create a task.")
async def create(title: str) -> Task:
    task = Task(id=str(len(_tasks) + 1), title=title)
    _tasks[task.id] = task
    for queue in _subscribers:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(task)
    return task


@tasks.ws.method(requires=public, summary="Delete a task.")
async def delete(task_id: str) -> bool:
    return _tasks.pop(task_id, None) is not None


@tasks.ws.stream(requires=public, summary="Stream task updates.")
async def updated() -> AsyncIterator[TaskUpdated]:
    # Each reader keeps the latest creation while it is busy.
    queue: asyncio.Queue[Task] = asyncio.Queue(maxsize=1)
    _subscribers.add(queue)
    try:
        while True:
            yield TaskUpdated(task=await queue.get())
    finally:
        _subscribers.remove(queue)


@tabs.ws.method(requires=public, summary="Open a browser tab.")
async def open(url: str) -> Tab:
    return Tab(id="tab-1", url=url)


@screencast.ws.method(requires=public, summary="Start the browser screencast.")
async def start(
    quality: int = 80,  # noqa: ARG001 -- the example shows the contract only
) -> None:
    return None


frames_router = Router(
    requires=public, prefix="/browser/screencast", namespace="browser.screencast"
)


@frames_router.stream(
    "",
    media_type="image/jpeg",
    summary="Raw screencast frames as binary WebSocket messages.",
)
async def frames() -> AsyncIterator[bytes]:
    yield b"\xff\xd8\xff\xd9"


@frames_router.stream(
    "/upload",
    input_media_type="video/webm",
    summary="Upload a recorded screencast as binary WebSocket messages.",
)
async def upload(recording: Inject[BinaryInput]) -> None:
    async for _chunk in recording:
        pass


@frames_router.stream(
    "/control",
    media_type="image/jpeg",
    input_media_type="application/x-input-event",
    summary="Receive frames while sending input events back.",
)
async def control(
    events: Inject[BinaryInput],
    output: Inject[BinaryOutput],
) -> None:
    async for _event in events:
        await output.send(b"\xff\xd8\xff\xd9")


cdp_router = Router(requires=public, prefix="/browser", namespace="browser")


@cdp_router.socket(
    "/cdp",
    protocol=CDP,
    raises=(BROWSER_NOT_FOUND,),
    summary="Proxy the Chrome DevTools Protocol unchanged.",
)
async def cdp(socket: Inject[TextSocket]) -> None:
    async for message in socket:
        await socket.send(message)


app = Composition(
    features=[
        Feature(
            name="automation",
            routers=[frames_router, cdp_router, tasks, tabs, screencast],
        ),
    ]
).build(FastAPI(title="Automation", description="Typed JSON-RPC API."))
