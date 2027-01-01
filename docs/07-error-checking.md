# 7. Error checking

Find exceptions that escape an operation but are missing from `raises=`:

```console
fastapi-canon check errors src --fail-on warning --require-complete
```

```text
service.py:24: CAN001 [app.router.complete_task] app.service.TaskNotFound: app.errors.task_not_found is missing from raises
  app.router.complete_task -> app.service.TaskService.complete
```

The checker never imports your app. Pass the import root or install the
[commit hook](25-structure.md#run-at-commit-time).

## Findings and CI

| Code | Meaning |
| --- | --- |
| `CAN001` | An application exception is mapped in the catalog but missing from the operation's combined `raises`. |
| `CAN002` | An application exception has no mapping in `raises` or the catalog. |
| `CAN003` | An unresolved call, raise or declaration. See [analysis boundaries](#analysis-boundaries). |
| `CAN004` | A fully analyzed operation's own `raises=` lists an error that no path raises. A note. |

| Option | Effect |
| --- | --- |
| `--fail-on warning` | Exit 1 for CAN001 and CAN002 |
| `--fail-on note` | Exit 1 for CAN001, CAN002 and CAN004 |
| `--require-complete` | Exit 1 for CAN003 |
| `--reference-root` | Add to configured reference roots. Follow shared code without checking its routes. |
| `--format json` | One report per application under `applications` |

Invalid input exits 2.

`CAN004` covers `raises=` on the operation only:

```python
# Errors of a router, Feature or gate are never reported.
router = Router(raises=[rate_limited])


@router.get("/tasks/{task_id}", raises=[task_missing, conflict])  # CAN004 for conflict
def get(task_id: int) -> Task:
    raise TaskNotFound
```

`CAN004` is a hint. An error that any provider in the scanned code raises counts as
raised for every operation. An error raised only outside the scanned code is reported as
unused. Add that package:

```console
fastapi-canon check errors src --reference-root ../shared/src --fail-on note
```

## Reviewed findings

Record a path you have reviewed. An entry without a match fails the run.

```toml
[[checks.errors.reviewed]]
operations = ["app.router.start_turn"]  # default: every operation
errors = ["app.memory.MemoryConflict"]
through = "app.replies.ReplyStream.produce"
reason = "The detached task records the failure."
```

## Several applications

```toml
# e2e/fastapi-canon.toml
name = "e2e"  # default: the file's directory name

[checks.errors]
roots = ["src"]
reference-roots = ["../backend/src"]
fail-on = "warning"  # error, warning or note
require-complete = false
```

```console
fastapi-canon check errors --reference-root ../shared/src
fastapi-canon check errors --config backend/fastapi-canon.toml --config e2e/fastapi-canon.toml
```

## Transports

| Checked | Notes |
| --- | --- |
| `@router.get()` and other methods | Includes dependencies and SSE generators |
| `@tasks.ws.method()`, `@tasks.ws.stream()` | Includes errors of their connection |
| `@router.socket()`, `@router.stream()`, `@router.webrtc()` | Includes the handshake |
| `@mcp.tool()`, `@mcp.resource(uri)`, `@mcp.prompt()` | `mcp = jobs.mcp` |

Gates, parent routers and operations contribute their `raises=`. The checker skips plain FastAPI
routers, `FastMCP` servers and `FastAPI(dependencies=...)`. Verify [feature errors](02-errors.md)
for global dependencies in OpenAPI.

```python
# Checks signed_in for HTTP, SSE and MCP operations without requires=.
# An operation in several applications is checked with each gate.
app = Application(features=[auth, projects], requires=signed_in)
```

Register handlers at module level. Annotate helpers that receive a router:

```python
def register(jobs: Router, tools: McpRoutes, sockets: WebSocketRoutes) -> None:
    jobs.add_api_route("/jobs", list_jobs)
    tools.tool()(load)
    sockets.method()(cancel)
```

## How the check works

It follows every call and assumes that:

- Annotations are accurate. Every branch may run except top-level `if __name__ == "__main__"` blocks.
- Installed packages, including those in a project's virtual environment, raise
  application exceptions only through callbacks. Include first-party packages in
  the roots or as `--reference-root`.
- The roots contain every application class.

```python
from contextlib import aclosing


async def total() -> int:
    result = 0
    # Catch Missing around the loop, where the generator runs.
    try:
        async with aclosing(items()) as events:
            async for item in events:
                result += item
    except Missing:
        return 0
    return result
```

Calls to a Dishka port follow the implementations that providers bind:

```python
class TaskProvider(Provider):
    # The return annotation names the port, the returned value the
    # implementation. A returned parameter binds its own type.
    @provide(scope=Scope.REQUEST)
    def task_repository(self, session: AsyncSession) -> TaskRepository:
        return SqlTaskRepository(session)

    verifier = provide(LocalTokenVerifier, provides=TokenVerifier, scope=Scope.APP)
    work = alias(source=Scoped[Service], provides=UnitOfWork[Service])
```

A class passed as an argument counts as constructed only where the callee calls it:

```python
isinstance(value, Home)  # not constructed
rows = list(map(Home, names))  # constructed, like default_factory=Home
plugin.register(Home)  # unknown library callable: CAN003 if Home() can raise


def build(factory: type[Home]) -> Home:
    return factory()  # constructed for build(Home)
```

A lambda parameter and a class pattern type their receiver:

```python
def using(work: Callable[[Timeline], list[str]]) -> list[str]: ...


using(lambda history: history.events())  # history is a Timeline

match value:
    case Timeline() as timeline:  # value and timeline are Timelines
        timeline.events()
```

## Analysis boundaries

`raise failure()` checks each declared exception type, including unions and local
helpers. For `Exception` or `BaseException`, it follows return statements.
Unresolved returns produce `CAN003` and skip `CAN004`.

| Cause | Fix |
| --- | --- |
| Unknown receiver in a generic method | Supply the concrete type, e.g. `Inject[Calls[PhoneCall]]` for `Calls[C: Call]` |
| Unknown exception from `raise failure()` | Give the helper a precise return type, e.g. `def failure() -> TaskNotFound:` |
| Unknown receiver: a lambda passed to an unannotated parameter, or a value retyped by a branch or loop | Annotate a local variable or use a named helper with an annotated parameter |
| `getattr(obj, name)()`, `eval`, `exec` | Call the function directly |
| Unknown receiver of a callback, e.g. `to_thread(config.save)` | Annotate the variable: `config: Config = load()` |
| Class from an untyped registry, e.g. `DRIVERS[name]()` | Annotate it: `DRIVERS: dict[str, type[Driver]]` |
| Function from a registry, e.g. `HANDLERS[name]()` | Call each function directly, e.g. in `match name:` |
| Class passed to an unknown library callable | Pass `lambda: Home()` if it constructs the class |
| Application decorators | Move the wrapped call out of the decorator |
| Import that is neither scanned nor installed | Pass its root |
| Abstract method without implementation | Add the root that implements it |
| Computed or mutated `raises=` lists, conditional mounts | Use a literal list and `Router(include=[child])` |
| `websocket=` that is not a `WebSocket(...)` | Pass the call or a module-level name |
| Route factories with parameters or conditions | Declare the router at module level |

---

Previous: [Client generation](06-codegen.md) · [Docs](README.md) · Next: [File transfers](08-file-transfers.md)
