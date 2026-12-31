# Development

Use Python 3.12–3.15, uv 0.9.2 or newer, Node.js 24 and pnpm 12.14.0.

## Set up

```console
uv sync --frozen --all-groups
pnpm install --frozen-lockfile --ignore-scripts
```

## Check changes

```console
uv run --frozen smelt check --changed
uv run --frozen python scripts/check.py all
uv run --frozen pre-commit run --config .pre-commit-config.yml --all-files
```

`all` runs `lint`, `types`, `test` and `clients`. Run one gate or path while
you work:

```console
uv run --frozen python scripts/check.py lint
uv run --frozen pytest tests/unit/error tests/integration/error tests/contract/error
uv run --frozen python scripts/check.py test --parallel-tests
```

## Regenerate clients

```console
uv run --frozen fastapi-canon generate --config tests/fixtures/sse/fastapi-canon.toml
uv run --frozen fastapi-canon generate --config tests/fixtures/sse/agent_runs/fastapi-canon.toml
uv run --frozen python scripts/check.py clients
```

WebSocket tests generate temporary clients. To refresh a socket contract, run
`uv run --frozen fastapi-canon generate --config tests/fixtures/socket_apps/typed_socket/fastapi-canon.toml`
with the affected project. Commit the contracts only. If generated code changed,
tell users to regenerate in the changelog.

## Pull request checks

| Changed input | Checks |
| --- | --- |
| `docs/`, root README, AGENTS, Smelt policy | Architecture and lint |
| Other Markdown, license | Documentation |
| Python tests | Architecture, lint, types and Python |
| Generators, generated SSE fixtures, Node manifests | The same plus clients |
| Library and reference service | The same plus PostgreSQL and telemetry |
| Python dependencies, release manifests | The same plus minimum dependencies and wheels |
| CI, other shared fixtures, other paths | Full matrix |

Add the `full-ci` label for the full matrix.

## Choose tests

- A bug needs one regression test that fails before the fix.
- New behavior needs a success case and its distinct failure cases.
- Documentation, formatting and refactors normally need no new test.

| Level | Covers | Test doubles |
| --- | --- | --- |
| Unit | Isolated behavior | At most one object-targeted patch |
| Integration | Collaboration and resource lifetimes | Real collaborators only |
| Contract | Schemas and APIs that consumers see | Real collaborators only |

Pick the smallest level that shows the failure. Run generated clients instead of comparing
their source text.

## Measure check and test times

```console
uv run --frozen python scripts/check.py all --report-dir dist/checks
uv run --frozen python scripts/benchmark_tests.py --rounds 3 --output dist/benchmarks/before.json
```

Compare medians with the same selection and cache state.

## Verify release artifacts

Run the [reference service](../../reference-service/README.md) against the built wheel.

```console
uv run --locked python scripts/check_distributions.py
uv run --locked python scripts/check_distributions.py --python 3.12 --dependencies minimum
uv run --frozen python scripts/check_telemetry.py --python 3.12
uv run --locked python scripts/check_streams.py
```

Generate and check both SDKs from a consumer's contract with a built wheel:

```console
uv build --package fastapi-canon --out-dir dist/fastapi-canon
uv run --isolated --no-project --no-cache --with "dist/fastapi-canon/fastapi_canon-VERSION-py3-none-any.whl[codegen]" --with ruff python -I scripts/check_openrpc.py PATH_TO_CONSUMER_OPENRPC_JSON
```

---

[Architecture](architecture.md) · [Guardrails](guardrails.md) · [API design](api-design.md) ·
[Releases](releases.md)
