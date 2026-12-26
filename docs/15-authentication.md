# 15. Authentication and access gates

A gate decides who may call an operation. It works on HTTP, SSE, WebSockets, WebRTC and MCP.

## Sign in and check access

```python
from starlette.requests import HTTPConnection
from fastapi_canon import Inject, Router, authenticated, gate

from app.features.sessions.presentation import errors


@authenticated(denied=login_required, raises=[login_unavailable])
async def signed_in(
    connection: HTTPConnection,
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(extract_token(connection))


@gate(requires=signed_in, raises=[errors.not_found, errors.access_denied])
async def open_session(
    session_id: UUID,
    user: Inject[CurrentUser],
    sessions: Inject[SessionAccess],
) -> Session:
    return await sessions.open(session_id, user.id)


router = Router(prefix="/{session_id}", requires=open_session)


@router.post("/star")
async def star(session: Inject[Session], sessions: Inject[Sessions]) -> SessionResponse:
    return await sessions.star(session)
```

| Gate returns | Behavior |
| --- | --- |
| A class | `Inject[T]` supplies the value. An exception from `raises=` denies access. |
| `bool` | Only `True` grants access. Set `denied=` to replace the `forbidden` problem. |

`denied=` is the 401 on `@authenticated()` and the 403 on a boolean `@gate()`.

- `Router(requires=...)` protects every operation. Put public routes on another router.
- Give each gate its own return class, without a Dishka provider for it.
- Return plain data. The gate's scope closes before a stream or WebSocket starts.

## Read request inputs

Gates accept `Header()`, `Cookie()` and `Query()`. A missing input answers 422.

```python
@gate(requires=signed_in)
def supported(x_client_version: Annotated[int, Header()]) -> bool:
    return x_client_version >= 3
```

## Use the user in a service

```python
class TaskService:
    def __init__(self, current_user: CurrentUser) -> None:
        self.user = current_user


class TaskProvider(Provider):
    service = provide(TaskService, scope=Scope.REQUEST)
```

## Trusted origins

With cookies, check the `Origin` header. CORS blocks neither WebSocket handshakes nor simple
POSTs.

```python
@gate()
def trusted_origin(connection: HTTPConnection) -> bool:
    origin = connection.headers.get("origin")
    if origin is None:
        return False  # scripts, native apps and same-origin GET requests
    return origin in origins
```

Return `True` for a missing `Origin` only if those clients may call the operation.
List the gate first: `requires=[trusted_origin, signed_in]`.

## More

- [Close a WebSocket when the login expires](websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry)
- [Test as a signed-in user](14-testing.md#replace-a-gates-result)
- [Assert which operations are public](23-checks-and-diagnostics.md#test-which-operations-are-public)
- [Bearer tokens in the reference service](../examples/reference-service/src/app/authentication/presentation/gates.py)
- [Renew credentials in clients](26-typescript-client.md#authentication)

---

Previous: [14. Testing](14-testing.md) · [Docs](README.md) · Next: [16. Logging](16-logging.md)
