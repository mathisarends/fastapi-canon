import asyncio
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi_canon import (
    Composition,
    Error,
    Feature,
    Inject,
    Router,
    WebSocket,
    WebSocketNamespace,
)
from fastapi_canon.websockets import (
    BinaryInput,
    BinaryOutput,
    MessageType,
    Socket,
    SocketProtocol,
)
from pydantic import BaseModel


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


tasks = WebSocketNamespace("tasks")
# Declared for the contract; clients without a binding get a generic socket.
CDP = SocketProtocol(name="cdp", version="1.3")

tabs = WebSocketNamespace("browser.tabs")
screencast = WebSocketNamespace("browser.screencast")

_tasks: dict[str, Task] = {}
_subscribers: set[asyncio.Queue[Task]] = set()


@tasks.method("list", summary="List all tasks.")
async def list_tasks() -> TaskList:
    return TaskList(tasks=list(_tasks.values()))


@tasks.method(summary="Create a task.")
async def create(title: str) -> Task:
    task = Task(id=str(len(_tasks) + 1), title=title)
    _tasks[task.id] = task
    for queue in _subscribers:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(task)
    return task


@tasks.method(summary="Delete a task.")
async def delete(task_id: str) -> bool:
    return _tasks.pop(task_id, None) is not None


@tasks.stream(summary="Stream task updates.")
async def updated() -> AsyncIterator[TaskUpdated]:
    # Each reader keeps the latest creation while it is busy.
    queue: asyncio.Queue[Task] = asyncio.Queue(maxsize=1)
    _subscribers.add(queue)
    try:
        while True:
            yield TaskUpdated(task=await queue.get())
    finally:
        _subscribers.remove(queue)


@tabs.method(summary="Open a browser tab.")
async def open(url: str) -> Tab:
    return Tab(id="tab-1", url=url)


@screencast.method(summary="Start the browser screencast.")
async def start(quality: int = 80) -> None:
    return None


frames_router = Router(prefix="/browser/screencast", namespace="browser.screencast")


@frames_router.stream(
    "",
    content_type="image/jpeg",
    summary="Raw screencast frames as binary WebSocket messages.",
    name="frames",
)
async def frames() -> AsyncIterator[bytes]:
    yield b"\xff\xd8\xff\xd9"


@frames_router.stream(
    "/upload",
    input_content_type="video/webm",
    summary="Upload a recorded screencast as binary WebSocket messages.",
    name="upload",
)
async def upload(recording: Inject[BinaryInput]) -> None:
    async for _chunk in recording:
        pass


@frames_router.stream(
    "/control",
    content_type="image/jpeg",
    input_content_type="application/x-input-event",
    summary="Receive frames while sending input events back.",
    name="control",
)
async def control(
    events: Inject[BinaryInput],
    output: Inject[BinaryOutput],
) -> None:
    async for _event in events:
        await output.send(b"\xff\xd8\xff\xd9")


cdp_router = Router(prefix="/browser", namespace="browser")


@cdp_router.socket(
    "/cdp",
    protocol=CDP,
    messages=(MessageType.TEXT,),
    raises=(BROWSER_NOT_FOUND,),
    summary="Proxy the Chrome DevTools Protocol unchanged.",
    name="cdp",
)
async def cdp(socket: Inject[Socket]) -> None:
    async for message in socket:
        await socket.send(message)


tasks_socket = WebSocket("/automation/rpc", namespaces=[tasks], name="production")
tabs_socket = WebSocket("/browser/rpc", namespaces=[tabs], name="browser")
screencast_socket = WebSocket(
    "/browser/stream",
    namespaces=[screencast],
    name="streaming",
    subprotocol="fastapi_canon.integrations.websockets.jsonrpc",
)
app = Composition(
    features=[
        Feature(
            name="automation",
            routers=[frames_router, cdp_router],
            sockets=[tasks_socket, tabs_socket, screencast_socket],
        ),
    ]
).build(FastAPI(title="Automation", description="Typed JSON-RPC API."))
