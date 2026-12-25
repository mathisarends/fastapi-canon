# 7. Error checking

Run the source checker to find application exceptions missing from the
`raises=` declarations of your [operations](#transports):

```console
fastapi-canon check errors src --strict --require-complete
```

Pass Python import roots: for `src/app/features/...`, use `src`, not `src/app`.
The checker parses source without importing the application, so it needs no
annotations or running services. Run it in the application's environment so that
installed dependencies are found.

Pass code shared with another application, such as its `Error` definitions, with
`--reference-root`. The checker follows its calls but ignores its routes,
`raises=` lists and Dishka providers.

With `Composition`, declaring an [error](02-errors.md) in `raises=` registers
its mapping and documents it on the affected operations.

## Several applications

Each `--config` file describes one application and is analyzed separately, so
provider bindings never mix. Paths are relative to the file:

```toml
# e2e/fastapi-canon.toml
name = "e2e"  # default: the file's directory name

[checks.errors]
roots = ["src"]
reference-roots = ["../backend/src"]
strict = true
require-complete = false
```

```console
fastapi-canon check errors --config backend/fastapi-canon.toml --config e2e/fastapi-canon.toml
```

Command-line `--strict` and `--require-complete` add to the configured policy.
In `pyproject.toml`, use `[tool.fastapi-canon.checks.errors]`. The exit status is
the highest of all applications.

JSON output for several files nests each report:
`{"schema_version": 1, "applications": [{"name": ..., "report": {...}}]}`.

## Reviewed findings

A finding is a possible path. Record one you have reviewed:

```toml
[[checks.errors.reviewed]]
operations = ["app.router.start_turn"]
errors = ["app.memory.MemoryConflict"]
through = "app.replies.ReplyStream.produce"
reason = "The detached task records the failure."
```

It accepts the `CAN001` or `CAN002` of each listed operation and error whose
trace contains `through`, and the output lists it. An entry without a match
fails the run, unless its operation is incomplete.

## Findings and CI

```text
service.py:24: CAN001 [app.router.complete_task] app.service.TaskNotFound: app.errors.task_not_found is missing from raises
  app.router.complete_task -> app.service.TaskService.complete
```

| Code | Meaning |
| --- | --- |
| `CAN001` | An application exception is mapped in the catalog but missing from the operation's combined `raises`. |
| `CAN002` | An application exception has no mapping in `raises` or the catalog. |
| `CAN003` | A call or declaration could not be resolved; see [analysis boundaries](#analysis-boundaries). |
| `CAN004` | A fully analyzed operation's own `raises=` lists an error that no path raises. A note, never a failure. |

The catalog is every `Error` referenced by a `raises=` or `errors=` keyword in the
scanned source. Gate, router and operation `raises` combine. The checker
follows named [gates](05-composition.md#access-gates) and their prerequisites,
including `error=` and `denied=` references. Dynamic gate factories report CAN003.

Default mode reports and exits zero. `--strict` exits one for CAN001/CAN002;
`--require-complete` exits one for CAN003 or a scan without
supported operations. Invalid roots, duplicate modules and syntax errors exit two.
The [quickstart](01-quickstart.md#step-6-check-for-drift-and-undeclared-errors) shows a minimal CI setup.

For `CAN001`, follow the trace. Add the error to `raises=` when clients should
handle it. Otherwise handle or translate the failure.

Text output ends with the causes of incomplete analysis, most affected
first. Use `--format json` for tools.

## Transports

| Declaration | Compared with |
| --- | --- |
| `@router.get(...)` and other HTTP methods | Endpoint and dependency failures against gate, router and operation `raises=`. |
| `@router.get(..., response_class=EventSourceResponse)` | The same, plus the stream body and generators it iterates. |
| `@tasks.ws.method` and `@tasks.ws.stream` on a `Router` | Failures against connection, router and operation `raises=`. |
| `@router.stream(...)` and `@router.socket(...)` | Handler failures against router and handler `raises=`. Handshake failures also against gates and parent routers. |
| `@webrtc(...)` | Gate and session failures against its `raises=`. |
| `@jobs.mcp.tool`, `resource` and `prompt` on a `Router` | Gate and handler failures against router and operation `raises=`. |

Module-level calls on functions from the roots are checked:

```python
jobs.mcp.tool(load)  # also mcp.prompt, ws.method and ws.stream
jobs.mcp.resource("jobs://all")(read)  # any decorator above
```

Nested calls, unresolved functions and stored decorators
(`register = jobs.ws.method()`) report `CAN003`.

Plain FastAPI routers and `FastMCP` servers are skipped.

A single unconditional module-level mount passes the parent's `raises`,
dependencies and `requires` to its HTTP children. Use `Router(include=[child])`
with a resolvable list or tuple, `parent.include_router(child)` or
`parent.include_routers(first, second)`.

## How the check works

For each operation, the checker follows every call and collects the application
exceptions that can escape. It assumes that every branch may run.

The checker assumes:

- **Libraries raise no application exceptions.** They reach your code only through
  callbacks, overridden methods, and hooks such as Pydantic validators.
- **Scanned code supplies every callable.** Calling a parameter or attribute
  follows the values that your code passes to it.
- **The roots contain every application class.** A `Protocol` or abstract method
  without a Dishka binding follows every scanned implementation.
- **Annotations are true.** Parameters, fields and return values have their
  annotated types, and `isinstance` narrows them.
- **Handlers catch by inheritance.** `except LibraryError` catches application
  exceptions that subclass it and nothing else.
- **Deferred bodies run later.** A handler does not catch errors of a generator
  expression or coroutine that it only creates.

Built-in and third-party exceptions, startup code and background tasks are not
checked.

### Dishka ports

Calls to a port follow the implementations that `Provider` classes in the roots
bind to it, without constructing a container:

```python
class TaskProvider(Provider):
    # The return annotation names the port, the returned value the
    # implementation. A returned parameter binds its own type.
    @provide(scope=Scope.REQUEST)
    def task_repository(self, session: AsyncSession) -> TaskRepository:
        return SqlTaskRepository(session)

    verifier = provide(LocalTokenVerifier, provides=TokenVerifier, scope=Scope.APP)
```

Several bindings of one port, including `override=True` and test providers,
contribute the union of their errors.

### WebSocket operations

Operations inherit `raises=` from their router, its parents and the `WebSocket`
of the router that owns their connection. Operations on the application
connection inherit the errors of `Composition(websocket=WebSocket(...))`. With
several compositions, only errors that all of them declare count.

Pass `WebSocket(...)` to `websocket=` directly or as a module-level name.
Anything else reports `CAN003`.

### Direct local route factories

A synchronous, undecorated factory without parameters may declare local routers,
their operations and helpers, and return them. Their operations get
names such as `app.create_router.<locals>.endpoint`.

## Analysis boundaries

These cases stay `CAN003`; the message names what to fix:

- **Ambiguous calls:** a method that application classes define, called on a
  receiver of unknown type. The message lists candidates; annotate the receiver,
  for example `payload: dict[str, object] = response.json()`.
- **Unknown callables:** a called parameter, attribute or `ContextVar` value that
  no scanned code supplies.
- **Dynamic dispatch:** `getattr` with a computed name, calling the result of
  `eval`, `exec`, `compile` or `__import__`, unresolved `super()` calls, and
  raising a value of unknown type.
- **Application decorators:** a decorator defined in the roots can wrap a call
  arbitrarily.
- **Transport narrowing:** a `WebSocketException` that may escape an HTTP
  operation through a connection of unknown origin.
- **Unlocated code:** imports that are neither scanned nor installed, or packages
  that contain a scanned root during a partial scan.
- **Ports without implementations:** an abstract method that no scanned class
  implements.
- **Dynamic contracts:** unresolved `raises`/`errors` sequences, reassigned or
  mutated declarations, conditional or repeated mounts with inherited contracts,
  and `Router` or customized WebSocket subclasses.
- **Unsupported route factories:** parameters, conditional setup, decorators,
  async or generator factories.

Measure the checker with
`uv run --locked python scripts/benchmark_errors.py --output dist/checker-benchmark.json`.

---

Previous: [Client generation](06-codegen.md) · [Learning path](README.md) · Next: [File transfers](08-file-transfers.md)
