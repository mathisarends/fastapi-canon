# 14. Testing

Tests derive their own app from the `Application` you serve:

```python
from fastapi_canon import Application

application = Application(
    name="shop", features=[orders, health], integrations=[database]
)
```

## Run the app

```python
from fastapi import FastAPI
from fastapi_canon.integrations.database import Database
from fastapi_canon.testing import Services, running
from httpx import ASGITransport, AsyncClient

ada = CurrentUser(id=1)


@pytest.fixture
def app() -> FastAPI:
    selected = application.for_test(
        features=["orders"], integrations=[Database.for_test()]
    )
    return selected.override(signed_in.returning(ada)).build()


@pytest.fixture
async def services(app: FastAPI) -> AsyncIterator[Services]:
    async with running(app) as services:
        yield services


async def test_lists_orders(app: FastAPI, services: Services) -> None:
    async with services.request(ada) as request:
        orders = await request.get(Orders)
        await orders.create("tea")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        assert len((await client.get("/orders")).json()) == 1

    assert await services.get(OrderCache) is not None
```

- `running(app)` runs startup and shutdown. It also takes a [`Worker`](13-background.md#check-and-test-every-process).
- `services.get()` resolves APP services.
- `services.request(...)` opens a REQUEST scope. `Inject[T]` receives the values you
  pass as if a gate had returned them.

Use `running(app)` with an async client and `with TestClient(app)` in synchronous
tests. Never combine them on one app, because both run its startup and shutdown.

Test WebSockets with [`WebSocketTestClient`](websockets/13-deployment-and-testing.md#test-the-application).

## Replace a gate's result

```python
from fastapi_canon import Gate


def app_as(login: Gate, user: CurrentUser) -> FastAPI:
    return application.override(login.returning(user)).build()


app = app_as(signed_in, ada)
```

This applies to HTTP routes, WebSockets, WebRTC and MCP operations. Earlier
gates still run. With `is_admin.returning(True)` alone, a request without a
login still gets a 401. Replace `signed_in` too.

`app.dependency_overrides.clear()` also removes gate results.

## Replace a provider

Call `.override(...)` with providers or gate results. Each call returns a copy
and keeps earlier replacements.

```python
base = Application(features=[projects]).override(FakeClockProvider)


def test_lists_projects() -> None:
    app = base.override(FakeProjectProvider).build()
    with TestClient(app) as client:
        assert client.get("/projects").json() == []
```

Overrides replace bindings from features or an integration's `providers()`.
Use a Dishka decorator in `final_providers()` to wrap an effective binding.
Rebinding an existing dependency in this phase fails the composition check.

## Select features

```python
app = application.for_test(
    features=["watchlist"],
    integrations=[Database.for_test()],
).build(background=False)
```

Only named features contribute routes and lifespans. All features contribute
providers and errors. `background=False` skips API jobs and their dependency checks.

Omit `integrations` to inherit everything, including the production database.
A list replaces all integrations. Use `[]` to disable all. Selected features keep
only contributions to enabled integrations.

Combine it with `.override(...)` in any order. The original application stays unchanged.

---

Previous: [13. Background](13-background.md) · [Docs](README.md) · Next: [15. Authentication](15-authentication.md)
