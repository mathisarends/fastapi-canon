# Canon concepts

## Composition

A `Router` groups operations. A `Feature` packages routers with providers that
construct their services. Register features and integrations on an `Application`.
Canon checks the dependency graph before serving requests. Use `Inject[T]` to
ask for a service by type.

## Access

A router gate protects every operation beneath it. An operation cannot opt out
with `public`. The application gate applies when neither the router nor the
operation declares access. Routes registered directly on FastAPI keep their
own access rules.

## Errors

Declare exceptions with `raises=` to describe failures to clients. A gate can
reject a request before streaming starts. Once SSE headers have gone out,
the generator reports failures through `canon.problem`.

## Lifetimes

Request-scoped services close before SSE iteration. For database work during
a stream, inject `Scoped[T]` and open a short scope per unit of work.
Release it before waiting for another message.

## Streams

An SSE client distinguishes completion (`canon.complete`), failure (`canon.problem`)
and a lost connection without either event. The application decides whether
work continues after a disconnect.

```python
from fastapi_canon import Inject, Resumable, Resume


@router.sse.get("/{run_id}/log", raises=[cursor_expired])
async def log(
    run_id: str, resume: Inject[Resume], runs: Inject[Runs]
) -> AsyncIterator[Resumable[RunEvent]]:
    # Replay entries after the cursor, then follow live ones without a gap.
    # WebSocket streams on router.ws.stream work the same way.
    async for entry in runs.follow(run_id, after=resume.after):
        yield Resumable(entry.event, cursor=entry.position)


# Entries can arrive twice after a disconnect. Make processing idempotent.
async for entry in client.runs.log(run_id="demo", resume=True):
    await save(entry)
```

## Contracts

Canon exports OpenAPI and OpenRPC from the same declarations that serve
requests. Regenerate clients after contract changes. Check for drift in CI
with `generate --check --diff`.

TypeScript clients use camelCase. Wire names and dictionary keys stay unchanged.

## Checks

Run `fastapi-canon check` to find configuration and declaration errors.
Static checks can miss code they cannot resolve. Review coverage and use
`--require-complete` on supported checks.

| Checked at startup with `for_test(features=[...])` | Not checked |
| --- | --- |
| Settings that selected features need, also through other features' providers | Settings that only other features need |
| Settings of middleware, enabled integrations and running jobs | Settings of disabled integrations |
| Settings of gates, even when `.returning(...)` replaces the result | Settings read with `container.get()`, which fail on first use |

## Upgrading

Follow the [changelog](../CHANGELOG.md) for each intervening release.
Check exports in the installed package's `__init__.py` and inspect signatures locally. Run
`fastapi-canon explain CODE` for a migration example and repair.
