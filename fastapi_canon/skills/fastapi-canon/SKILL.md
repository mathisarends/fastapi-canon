---
name: fastapi-canon
description: Find and use Canon APIs when building or reviewing FastAPI apps that depend on fastapi-canon. For consumer projects only.
---

# FastAPI Canon

Start with a similar feature in the app. Open only the references you need.

- [HTTP](references/feature.md) — `Router`, access gates, Problem Details and files
- [App wiring](references/layout.md) — `Feature`, `Application`, Dishka, logs and tracing
- [Resources](references/resources.md) — database transactions, streams, jobs and queues
- [Transports](references/transports.md) — SSE, WebSockets, WebRTC and MCP tools
- [Contracts and checks](references/testing.md) — inspect routes, test, export schemas and generate SDKs

Inspect one public symbol in the project's Python environment to find its
signature and source. Report only the APIs relevant to the task.

```sh
python -c "import inspect, fastapi_canon as c; f = c.Router.get; print(inspect.signature(f), inspect.getsourcefile(f))"
```

Follow typed options such as `Unpack[NativeRouteKwargs]` to their definition.
Look for optional capabilities under `fastapi_canon.integrations`.
Check the installed package's exports and type hints. Use
`fastapi-canon --help` for commands and `fastapi-canon explain CODE` for diagnostics.
