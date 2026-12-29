# 15. Authentication and access gates

## Declare access

Every Canon operation needs a gate or `requires=public` after composition.

```python
from fastapi_canon import Router, WebSocket, public

health = Router(prefix="/health", requires=public)


@health.get("/live")
async def live() -> str:
    return "ok"


auth = Router()


@auth.post("/login", requires=public)
async def login(body: Credentials) -> Token: ...


projects = Router(prefix="/projects", requires=signed_in)


@projects.delete("/{project_id}", requires=project_admin)
async def remove(project_id: UUID) -> None: ...
```

| Declaration | Applies to |
| --- | --- |
| `Router(requires=public)` | Descendants may add gates. |
| `Router(requires=signed_in)` | Descendants inherit all gates. Declaring `public` below a gate fails composition. |
| `Router()` | Inherit access or decide per operation. |
| `WebSocket(requires=signed_in)` | Handshake only. Declare [call access](20-routers.md#protect-websocket-operations) separately. |

```python
chat = Router(namespace="chat", websocket=WebSocket("/chat", requires=signed_in))


@chat.ws.method(requires=public)
async def version() -> int:
    return 1


@chat.ws.stream(requires=project_member)
async def changes(project_id: UUID) -> AsyncIterator[Change]: ...
```

```console
fastapi-canon check composition --composition shop.main:composition
```

Review each [reported declaration](23-checks-and-diagnostics.md#test-which-operations-are-public).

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

- Lists run in order. Put prerequisites first.
- Give each gate its own return class, without a Dishka provider for it.
- Return plain data. The gate's scope closes before a stream or WebSocket starts.

## Bind an action

```python
from fastapi_canon import Gate


def can(action: ProjectPermission) -> Gate:
    @gate(requires=project_member)
    def check(membership: Inject[Membership]) -> bool:
        return action in membership.permissions

    return check


@projects.delete("/{project_id}", requires=can(ProjectPermission.DELETE))
async def delete(project_id: UUID) -> None: ...
```

Return the local gate directly for `check errors`.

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

## Credential renewal

Use `error.renewal` across HTTP, SSE and WebSockets. A 401 alone cannot establish
that a user signed out.

| `error.renewal` | [Python](06-codegen.md#credential-renewal) and [TypeScript](26-typescript-client.md#authentication) |
| --- | --- |
| `"rejected"` | The callback raised a 401. HTTP and SSE keep the original 401. |
| `"failed"` | Other callback errors give every waiter a `TransportError` with code `credentials_renewal_failed`. TypeScript renewal timeouts use `credentials_renewal_timeout`. |
| `"declined"` | The callback returned false for this request. Other requests can still renew. |
| `"renewed"` | Renewal succeeded. The original 401 remains because the client skipped replay. |
| `None` or `undefined` | No renewal outcome for this error |

Let the callback propagate the SDK's `ApiError`. Python also recognizes HTTPX
status errors and TypeScript recognizes a thrown `Response`. Inspect the original
error in `__cause__` or `cause`.

For [WebSocket reconnects](websockets/08-clients.md#reconnect), check the error when the connection closes.

## More

- [Close a WebSocket when the login expires](websockets/03-connections-and-lifecycle.md#authentication-and-credential-expiry)
- [Test as a signed-in user](14-testing.md#replace-a-gates-result)
- [Assert which operations are public](23-checks-and-diagnostics.md#test-which-operations-are-public)
- [Bearer tokens in the reference service](../examples/reference-service/src/app/authentication/presentation/gates.py)

---

Previous: [14. Testing](14-testing.md) · [Docs](README.md) · Next: [16. Logging](16-logging.md)
