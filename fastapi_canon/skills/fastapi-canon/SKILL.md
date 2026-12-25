---
name: fastapi-canon
description: Find and use Canon APIs when building or reviewing FastAPI apps that depend on fastapi-canon. For consumer projects only.
---

# FastAPI Canon

Start with a similar feature in the app. Open only the references you need.

- [HTTP](references/feature.md) — `Router`, access gates, Problem Details and files
- [App wiring](references/layout.md) — `Feature`, `Composition`, Dishka, logs and tracing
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
Check the relevant package's `__init__.py` for exports or consult the
[public API guide](https://github.com/mathisarends/fastapi-canon/blob/main/docs/21-public-api.md).
Prefer the installed version when they differ.
