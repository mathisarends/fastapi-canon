# 15. Authentication and access gates

## Sign in and check access

```python
from typing import Annotated

from fastapi_canon import Bearer, Inject, Router, authenticated, gate

from . import errors


@authenticated(denied=errors.LOGIN_REQUIRED, raises=[errors.LOGIN_UNAVAILABLE])
async def signed_in(
    token: Annotated[str, Bearer()],
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(token)


@gate(requires=signed_in, raises=[errors.NOT_FOUND, errors.ACCESS_DENIED])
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
| A class | Inject with `Inject[T]`. Declared exceptions deny access. |
| `bool` | Only `True` grants access. `denied=` replaces `forbidden`. |

`denied=` requires no-argument exceptions (401 for authentication, 403 for boolean gates).

- `Router(requires=...)` protects every operation. Separate public routes.
- Lists and `&` run left-to-right. Shared prerequisites run once.
- Inject only values guaranteed on success. Exclude their classes from providers.
- Return plain data. Gate scopes close before streams and WebSockets start.

## Protect every operation by default

```python
from fastapi_canon import Application, Router, public

application = Application(features=[auth, projects], requires=signed_in)
router = Router(prefix="/projects")


@router.get("")
async def list_projects(user: Inject[CurrentUser]) -> list[Project]: ...


@router.delete("/{project_id}", requires=admin)
async def delete_project(project_id: UUID) -> None: ...


@router.post("/login", requires=public)
async def login(credentials: Credentials) -> Token: ...
```

| Declaration | Access |
| --- | --- |
| No `requires=` on the operation or a router above | The application's gate |
| `requires=admin` on the operation or a router above | `admin` alone |
| `requires=public` on the operation or a router above | Open |
| [`McpMount`](12-mcp.md#ship-a-skill-with-your-tools) | Application default unless the mount declares `requires=` |

- `public` below a router gate fails.
- A router's own connection takes the gate at its handshake.
- Native WebSocket routes and ASGI mounts need `Router(requires=public)`.
- Routes on the FastAPI app stay open.

## Read a cookie or API key

```python
from fastapi_canon import ApiKeyHeader, CookieAuth, ref

settings = ref(AuthSettings)
access_token = CookieAuth(
    settings.access_cookie,
    scheme_name="AccessToken",
    description="Authenticates signed-in users.",
)
service_key = ApiKeyHeader("X-API-Key", scheme_name="ServiceKey")


@authenticated(denied=errors.LOGIN_REQUIRED)
async def browser(
    token: Annotated[str, access_token],
    auth: Inject[AuthenticationService],
) -> CurrentUser:
    return await auth.authenticate(token)


@authenticated(denied=errors.LOGIN_REQUIRED)
async def service(
    key: Annotated[str, service_key],
    auth: Inject[AuthenticationService],
) -> ServiceAccount:
    return await auth.verify_key(key)


access = browser | service
```

| Input | Rule |
| --- | --- |
| Credential | One per gate. WebSockets use the handshake. |
| Name | Literal or `ref(AuthSettings).field`. OpenAPI exposes names. Never reference secrets. |
| Settings | Cached synchronous APP provider without managed resources. |
| OpenAPI | Use `description=` and distinct, stable `scheme_name=` values. |
| Conflicts | `Application.check()` compares known fields. `build()` resolves settings. |
| Defaults | `access_token` → `AccessToken`, `X-Key` → `XKey`, `Bearer()` → `HTTPBearer` |

| First credential | Result |
| --- | --- |
| Missing | Try the next credential. None present returns the last 401. |
| Empty, invalid or expired | Stop with 401. |
| Valid | Use this identity. |

Missing credentials skip public alternatives. Return the same type for injection.

```yaml
# Required cookie, no scopes
security: [{AccessToken: []}]
```

```yaml
# AND
security: [{AccessToken: [], ServiceKey: []}]
```

```yaml
# OR
security: [{AccessToken: []}, {ServiceKey: []}]
```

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

## Read request inputs

Missing required `Header()`, `Cookie()` or `Query()` inputs, including aliases, return
422 only when their gate runs.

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
- [Require a gate on every operation](23-checks-and-diagnostics.md#require-access-gates)
- [Bearer tokens in the reference service](../reference-service/src/app/authentication/presentation/gates.py)

---

Previous: [14. Testing](14-testing.md) · [Docs](README.md) · Next: [16. Logging](16-logging.md)
