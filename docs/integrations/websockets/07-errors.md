# Typed errors

Declare the errors that clients should handle. Reuse your Canon
[`Error`](../../02-errors.md) definitions in `raises=`, or define an `RpcError` with
typed details:

```python
from fastapi_canon.websockets import RpcError
from pydantic import BaseModel


class MissingTaskDetails(BaseModel):
    task_id: int


class MissingTaskError(RpcError):
    code = "task_missing"
    rpc_code = -32004
    message = "Task not found"
    details: MissingTaskDetails
```

Declare expected errors on a method and raise them with a details model or its
fields:

```python
@tasks.method(raises=(MissingTaskError,))
async def get(task_id: int) -> Task:
    task = await find_task(task_id)
    if task is None:
        raise MissingTaskError(task_id=task_id)
    return task
```

Generated clients raise the same error class. On the wire, the application code and
details are in `error.data`.

## Defaults and rules

| Setting | Default | Rule |
| --- | --- | --- |
| `code` | From the class name: `MissingTaskError` becomes `missing_task` | Lowercase letters, digits and underscores. Unique per contract. |
| `message` | From the code | |
| `rpc_code` | `-32000` | Not a reserved JSON-RPC code |
| `details` | None | A Pydantic model |

Identify errors by `error.data.code`. Several errors can share a numeric code.

Set `raises=` on the socket for errors shared by all methods.

```python
tasks = WebSocket("/rpc", default_namespace="tasks", raises=(PermissionDeniedError,))
```

Methods add their own errors to the socket's. Undeclared errors are logged and
answered with `internal_error`. Built-in protocol errors need no declaration.

## Bind domain exceptions

An `RpcErrorBinding` turns a domain exception into an RPC error, so your domain code
needs no Canon import:

```python
# tasks/exceptions.py
class TaskNotFound(Exception):
    def __init__(self, task_id: int) -> None:
        self.task_id = task_id
```

```python
# tasks/rpc_errors.py
from fastapi_canon.websockets import RpcErrorBinding, RpcRejection
from pydantic import BaseModel


class TaskRef(BaseModel):
    task_id: int


task_not_found = RpcErrorBinding(
    TaskNotFound,
    message="Task not found",
    details=TaskRef,
    rejection=RpcRejection.NOT_FOUND,
)
```

Declare the binding in `raises=` like an `RpcError` subclass. A method that
lets `TaskNotFound` escape answers with the `task_not_found` error:

```python
@tasks.method(raises=[task_not_found])
async def get(task_id: int, repository: Inject[TaskRepository]) -> Task:
    return await repository.get(task_id)
```

Bindings have the same settings as an `RpcError`:

- `details=` takes a model that Canon fills from the exception's attributes, or a
  function such as `def lock_details(error: TaskLocked) -> LockDetails`.
- `message=` takes a string or a function of the exception.
- `rejection=` applies when the failure
  [ends a connection](03-connections-and-events.md#map-failures-to-rejections)
  instead of a call.

The most specific exception class wins. A method's binding overrides the one of its
namespace, and a child namespace's overrides its parent's:

```python
permission_denied = RpcErrorBinding(PermissionError, code="permission_denied")
admin_required = RpcErrorBinding(PermissionError, code="admin_required")

tasks = WebSocket("/rpc", default_namespace="tasks", raises=[permission_denied])


@tasks.method(raises=[admin_required])
async def delete(task_id: int) -> None:
    raise PermissionError()
```

`tasks.delete` answers with `admin_required`. Other operations keep
`permission_denied`.

Test that a binding can build its details, because a static check cannot prove it:

```python
task_not_found.check(TaskNotFound(1))
```

Message streams accept `raises=` too. A failure ends the stream, and the client's
iterator raises the declared error.

## Unexpected exceptions

An unexpected exception answers with `-32603` and `internal_error`. Only the server
log contains its text.

| Failure | What generated clients raise |
| --- | --- |
| Declared `RpcError` or binding | Its own class |
| Declared Canon `Error` | `ProblemError`; inspect `problem.code` |
| Anything else from the server | `RpcRemoteError` with `code` and `rpc_code` / `rpcCode` |
| Connection problem | [`RpcTransportError`](08-clients.md#errors-on-the-client) |

## Generated client behavior

Catch the concrete class to read its typed details:

```python
from tasks_client import MissingTaskError

try:
    await client.tasks.get(task_id=42)
except MissingTaskError as error:
    print(error.details.task_id)
```

```ts
import { MissingTaskError } from "./tasks-client";

try {
  await client.tasks.get({ taskId: 42 });
} catch (error) {
  if (error instanceof MissingTaskError) {
    console.log(error.details.taskId);
  }
}
```

Python validates responses and details against the generated models. TypeScript
only types them.

[Back to documentation](../../04-websockets.md)
