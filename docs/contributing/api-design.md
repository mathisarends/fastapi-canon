# API design

1. **One way per task.** Delete a second way. Do not document it as advanced.
2. **One declaration per fact.** Canon derives what each transport sends from `raises=`,
   `requires=` and `Inject`.
3. **One type per concept.** `Error` describes a failure on every transport.
4. **Canon assembles.** Applications declare. They do not mount, serve or export by hand.
5. **Short names.** The import path names the package, so names carry no `Canon` prefix.
   `CanonResponse` keeps it, because `Response` would hide FastAPI's class.
6. **Small facades.** Give each public name one import path with at most three dots.
   Use `fastapi_canon` for apps, `fastapi_canon.integrations` for infrastructure and
   `fastapi_canon.testing` for tests. Show each name in a [guide](../21-public-api.md).

```python
@router.get("/{task_id}", requires=signed_in, raises=[task_missing])
async def get(task_id: int, service: Inject[TaskService]) -> Task: ...


app = Composition(features=[Feature(name="tasks", routers=[router])]).build(FastAPI())
```

## One failure, one declaration

| Failure | Client receives |
| --- | --- |
| Before acceptance | The status with Problem Details |
| WebSocket call or message stream | A JSON-RPC error with the problem |
| Socket or binary stream after acceptance | A close with `code` as the reason |

Clients branch on `code`, never on a title or numeric JSON-RPC code.

## Change the API

Replace a name without an alias. Show the before and after under `### Breaking changes` in
the [changelog](../../CHANGELOG.md).
