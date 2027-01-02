# Canon concepts

## Composition

A `Router` groups operations. A `Feature` packages routers with providers that
construct their services. Register features and integrations on an `Application`.
Canon checks the dependency graph before serving requests. `Inject[T]`
requests a service by type.

```python
members = Router(namespace="members")
projects = Router(namespace="projects", include=[members])  # projects.members.*

# Wire presenters in presentation/provider.py or presentation/providers/.
feature = Feature(
    name="projects",
    routers=[projects],
    providers=[ProjectProvider, PresentationProvider],
)
```

```python
# ref() reads settings at startup, in these places only
settings = ref(AppSettings)

# middleware=: any argument, also inside a list, tuple, set or dict
Middleware(CORSMiddleware, allow_origins=[settings.frontend_url])
# integrations=: these Logging options and dependencies=,
# the Database url and top-level engine_options
Logging(level=settings.level, format=settings.format, stream=settings.stream)
Database(url=settings.database_url, engine_options={"echo": settings.echo})
# background=: intervals, concurrency, lease and grace periods
Application(background=[jobs], grace_seconds=settings.grace_seconds)
# requires=: the name of CookieAuth and ApiKeyHeader, read by build()
CookieAuth(settings.session_cookie)
```

## Access

A router gate protects every operation beneath it. An operation cannot opt out
with `public`. The application gate applies when neither the router nor the
operation declares access. Routes registered directly on FastAPI keep their
own access rules.

## Errors

Declare exceptions with `raises=` to describe failures to clients. A gate can
reject a request before streaming starts. After SSE headers are sent,
the generator reports failures through `canon.problem`.

## Lifetimes

Request-scoped services close before SSE iteration. For database work during
a stream, inject `Scoped[T]` and open a short scope per unit of work.
Release it before waiting for another message.

## Streams

An SSE client distinguishes completion (`canon.complete`), failure (`canon.problem`)
and a lost connection without either event. The application decides whether
work continues after a disconnect.

## Contracts

Canon exports OpenAPI and OpenRPC from the same declarations that serve
requests. Regenerate clients after contract changes. Check for drift in CI
with `generate --check --diff`.

TypeScript clients use camelCase. Wire names and dictionary keys stay unchanged.

## Checks

`fastapi-canon check` finds configuration and declaration errors.
Static checks can miss unresolvable code. Review coverage and use
`--require-complete` on supported checks.

```python
# Startup prints the error type, never the text or a value.
raise PydanticCustomError("relay_incomplete", "RELAY_URL needs RELAY_SECRET")
```

```console
$ fastapi-canon settings check app:application
Invalid settings for RelaySettings
  relay_incomplete
Invalid settings for DatabaseSettings
  DATABASE_URL: missing
```

With `for_test(features=[...])`, startup checks only settings the test needs:

| Checked | Not checked |
| --- | --- |
| Settings that selected features need, also through other features' providers | Settings that only other features need |
| Settings of middleware, enabled integrations and running jobs | Settings of disabled integrations |
| Settings of gates, even when `.returning(...)` replaces the result | Settings read with `container.get()`, which fail on first use |

## Upgrading

Follow the [changelog](../CHANGELOG.md) for each intervening release.
Check exports in the installed package's `__init__.py` and inspect signatures locally.
`fastapi-canon explain CODE` shows a migration example and repair.
