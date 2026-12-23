# Typed errors

Declare the failures that clients should handle. Canon answers a failed call with a
JSON-RPC error that carries the [`Error`](../../02-errors.md) as a problem.

```python
from fastapi_canon import Error, Inject, WebSocket, WebSocketNamespace
from pydantic import BaseModel


class TaskNotFound(Exception):
    def __init__(self, task_id: int) -> None:
        self.task_id = task_id


class TaskRef(BaseModel):
    task_id: int


def task_ref(error: TaskNotFound) -> TaskRef:
    return TaskRef(task_id=error.task_id)


task_not_found = Error(
    error=TaskNotFound, status=404, code="task_not_found", extensions=task_ref
)

tasks = WebSocketNamespace("tasks")


@tasks.method(raises=[task_not_found])
async def get(task_id: int, repository: Inject[TaskRepository]) -> Task:
    return await repository.get(task_id)


socket = WebSocket("/ws", namespaces=[tasks])
```

The repository raises `TaskNotFound` and needs no Canon import. Message streams accept
`raises=` too. A failure ends the stream, and the client's iterator raises the error.

## Share errors

Set `raises=` on the socket or a namespace for errors that all its methods and message
streams share. Methods add their own:

```python
tasks = WebSocketNamespace("tasks")
socket = WebSocket("/ws", namespaces=[tasks], raises=[permission_denied])
```

Every namespace of the socket inherits these errors. The most specific exception class
wins.
Use one `Error` per exception class; a second one fails at startup.

Errors on a parent `Router` only cover the connection setup. Declare the errors of
calls on the socket.

## Handle errors in generated clients

Each error becomes a class named after its `code`. Read its fields from `problem`:

```python
from tasks_client import TaskNotFoundError

try:
    await client.tasks.get(task_id=42)
except TaskNotFoundError as error:
    print(error.problem.task_id)
```

```ts
import { TaskNotFoundError } from "./tasks-client";

try {
  await client.tasks.get({ taskId: 42 });
} catch (error) {
  if (error instanceof TaskNotFoundError) {
    console.log(error.problem.task_id);
  }
}
```

Python validates the fields against the generated models. TypeScript only types them.

| Failure | What generated clients raise |
| --- | --- |
| Declared error | Its own class, a `ProblemError` |
| Undeclared exception or protocol error | `WebSocketRemoteError` with `code` |
| Connection problem | [`WebSocketTransportError`](08-clients.md#errors-on-the-client) |

## Read errors on the wire

The numeric JSON-RPC code of a declared error is always `-32000`. Tell errors apart by
the problem's `code`:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": {
    "code": -32000,
    "message": "Task not found",
    "data": {
      "problem": {
        "type": "urn:fastapi-canon:problem/task_not_found",
        "title": "Task not found",
        "code": "task_not_found",
        "task_id": 42
      }
    }
  }
}
```

Built-in errors carry `error.data.code` instead. An undeclared exception answers with
`-32603` and `internal_error`, and only the server log contains its text.

[Back to documentation](../../04-websockets.md)
