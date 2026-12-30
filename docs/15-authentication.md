# 15. Authentication and access gates

Verify credentials in your service.

## Sign in and check access

```python
from typing import Annotated

from fastapi_canon import Bearer, Inject, Router, authenticated, gate

from app.features.sessions.presentation import errors


@authenticated(denied=login_required, raises=[login_unavailable])
async def signed_in(
    token: Annotated[str, Bearer()],
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(token)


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

Use exceptions callable without arguments for `denied=` (401 for authentication,
403 for boolean gates).

- `Router(requires=...)` protects every operation. Put public routes on another router.
- Lists and `&` run left to right. Shared prerequisites run once.
- Inject values supplied on every successful path. Keep their classes out of providers.
- Return plain data. The gate's scope closes before a stream or WebSocket starts.

## Read a cookie or API key

```python
from fastapi_canon import ApiKeyHeader, CookieAuth, ref

settings = ref(AuthSettings)


@authenticated(denied=login_required)
async def browser(
    token: Annotated[str, CookieAuth(settings.access_cookie)],
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(token)


@authenticated(denied=login_required)
async def service(
    key: Annotated[str, ApiKeyHeader("X-API-Key")],
    auth: Inject[AuthenticationService],
) -> ServiceAccount:
    return await auth.verify_key(key)
```

| Input | Rule |
| --- | --- |
| Credential | Declare one per authentication gate. WebSocket methods read the handshake. |
| Name | Use a literal or `ref(AuthSettings).field`. Names appear in OpenAPI. Never reference secret values. |
| Settings | Register a cached synchronous APP provider without managed resources. Building the app resolves the settings for export. |

```python
access = browser | service  # Prefer the cookie
```

| First credential | Result |
| --- | --- |
| Missing | Try the next credential. If all are missing, return the last 401. |
| Empty, invalid or expired | Stop with 401. |
| Valid | Use this identity. |

Both branches must declare credentials. Return the same type for injection.

## Bind an action

```python
from fastapi_canon import permission


@permission(requires=project_member)
def can(action: ProjectPermission, membership: Inject[Membership]) -> bool:
    return action in membership.permissions


@projects.delete("/{project_id}", requires=can(ProjectPermission.DELETE))
async def delete(membership: Inject[Membership]) -> None: ...


read_access = project_member & (
    can(ProjectPermission.WRITE) | can(ProjectPermission.READ)
)


@projects.ws.method(requires=read_access)
async def read(membership: Inject[Membership]) -> Project: ...
```

Bind actions at registration. Override individual gates with `.returning(True)`.

| Expression | Result |
| --- | --- |
| `a & b` | Run `b` only if `a` succeeds. |
| `a \| b` | Try `b` on `False` or a missing alternative credential. Exceptions stop evaluation. |
| Both deny | Return the last denial. |

| Gate input | Supplied by |
| --- | --- |
| HTTP, SSE or WebSocket handshake | URL path, explicit request inputs |
| WebSocket method or stream | Connection path, including router prefixes, or named message parameter |
| MCP operation | Operation argument or request metadata |
| `Inject[T]` | Gate result or service |

```yaml
# AND
security: [{CookieAuth_name_sid: [], ApiKeyHeader_name_X-Key: []}]
```

```yaml
# OR
security: [{CookieAuth_name_sid: []}, {ApiKeyHeader_name_X-Key: []}]
```

## Read request inputs

Gates accept `Header()`, `Cookie()` and `Query()`. Missing required inputs return
422 only when their gate runs. This also applies to type aliases.

```python
@gate(requires=signed_in)
def supported(x_client_version: Annotated[int, Header()]) -> bool:
    return x_client_version >= 3


@gate()
def api_key(x_api_key: Annotated[str, Header()], keys: Inject[Keys]) -> bool:
    return keys.valid(x_api_key)


reports_router = Router()


@reports_router.get("/reports", requires=valid_session | api_key)
async def reports() -> list[Report]: ...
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
from starlette.requests import HTTPConnection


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
