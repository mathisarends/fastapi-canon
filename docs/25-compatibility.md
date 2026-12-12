# 25. Compatibility

[Canon 0.36.0](https://pypi.org/project/fastapi-canon/0.36.0/) supports
Python 3.12–3.15 and generates [Python and TypeScript app SDKs](06-codegen.md).
See the [upgrade guide](24-upgrading.md) and
[verified releases](93-releases.md#current-versions) for earlier versions.

## Package versions

Install `fastapi-canon` with the [extras](21-public-api.md#package-and-dependencies)
you use. All integrations share the Canon version.

| Dependency | Supported range |
| --- | --- |
| Python | 3.12 to 3.15 |
| FastAPI | >=0.165,<1 |
| Dishka | >=1.10,<1.11 |
| Pydantic | >=2.9,<3 for core, >=2.11.2,<3 for codegen and SSE, >=2.11,<3 for WebSockets |
| MCP | FastMCP >=4.2,<5 and Pydantic >=2.12,<3 |
| WebRTC engine | aiortc >=1.14,<1.16 with cryptography >=44 except 51.0.0 |

[Package metadata](../pyproject.toml) lists all bounds. The [lockfile](../uv.lock)
pins development versions.

## Verification scope

The 0.36.0 release passed Linux checks on Python 3.12–3.15, Windows checks on
3.14 and 3.15, PostgreSQL, Chromium, minimum and current dependency checks,
and all 16 public-index installations.

The [wheel checks](90-contributing.md#verify-release-artifacts) install the
core, individual extras and combined configurations in fresh environments.
Minimum checks resolve the lowest compatible direct dependencies. Transitive
dependencies resolve normally.

- SSE clients run with HTTPX or HTTPX2. The Python app SDK defaults to HTTPX2.
- WebRTC browser checks use Chromium and aiortc. Test your own TURN, NAT and
  proxy configuration before deployment.
- [RPC contract checks](95-rpc-parity.md) cover generated clients. Verify
  mounting, authentication and application dependencies in the consuming app.

## Upstream internals

Canon relies on some upstream behavior that is not documented as public API.

| Upstream | Internal behavior | Used by | Guard |
| --- | --- | --- | --- |
| FastAPI | `app._telemetry` configuration dictionary | `otel` native bridge | Field check before installation; telemetry bridge check |
| FastAPI | `APIRoute.dependant` / `Dependant` fields and `ModelField` attributes | Composition inspection, WebRTC contracts | Introspection and contract tests |
| FastAPI | `iter_route_contexts` and `RouteContext` | Effective route paths, contract export and selection | Core minimum 0.165.0; 0.143.1 is the first version with WebSocket paths for included routers; route and contract tests |
| FastAPI | Mutating `router.routes` before `include_router` | Request-scope installation | Scope tests for direct and included routes |
| FastAPI | `openapi_extra` passed by identity to included routes | Declaration origins and endpoint lookup | Introspection tests through nested includes |
| Dishka | Container registry, provider factories and `__dishka_orig_func__` | Composition checks, injected routes | Range `<1.11` |
| Dishka | `dishka.integrations.base` injection helpers | HTTP, WebSocket and WebRTC injection | Range `<1.11` |
| aiortc | Transceiver `_codecs` / `_headerExtensions` | Re-offers keep negotiated codecs | Range `<1.16` |
| aioice | `_connection._nominated` / `_protocols` | Selected-pair stats, Windows close workaround | Best effort; failures are suppressed |

The weekly upstream canary tests newer dependencies within the declared ranges.
Check a specific FastAPI version with
`uv run --frozen python scripts/check_telemetry_compatibility.py --python 3.12 --fastapi VERSION`.

## Earlier releases

[Release records](93-releases.md#current-versions) link to the original CI runs,
manifests and artifacts, including the standalone transport packages.
[Historical compatibility results](https://github.com/mathisarends/fastapi-canon/blob/e58401ea130e059d42b93e0712e6821b6d8d5adb/docs/25-compatibility.md)
retain the dependency combinations and recovery notes for those releases.
