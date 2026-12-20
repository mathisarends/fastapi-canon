# 90. Contributing

Use Python 3.12–3.15, uv 0.9.2 or newer, Node.js 24 and pnpm 12.14.0.
Run commands from the repository root.

## Set up

```console
uv sync --frozen --all-groups
pnpm install --frozen-lockfile --ignore-scripts
uv run --frozen smelt context <module-or-path>
```

Read [architecture](91-architecture.md) before changing boundaries or test layout.
Use English for repository Markdown and `.yml` for repository-owned YAML,
preserving tool-defined names such as `pnpm-lock.yaml`.

## Check changes

```console
uv run --frozen smelt check --config smelt.yml --changed --fail-on warning --format json
uv run --frozen python scripts/check.py all
uv run --frozen pre-commit run --config .pre-commit-config.yml --all-files
```

The `all` gate runs architecture, lint/format, types, Python tests, client drift,
`ty` on generated Python clients and TypeScript runtime/coverage checks. Each
gate can also run separately: `architecture`, `lint`, `types`, `test` or `clients`.
Warnings fail the [architecture policy](92-architecture-guardrails.md).
Inspect hook fixes and rerun affected checks.

All library Python tests share one root invocation. Select paths for focused work:

```console
uv run --frozen pytest tests/unit/error tests/integration/error tests/contract/error
```

To reproduce the CI run with four workers, use
`uv run --frozen python scripts/check.py test --parallel-tests`. Each test file
runs on one worker.
The test gate also runs the reference service's application suite. Regenerate
committed clients through their generators before checking drift.

## Regenerate clients

```console
uv run --frozen python scripts/sse/codegen.py
uv run --frozen fastapi-canon websockets generate --config examples/websockets/generated_clients/rpcgen.toml
uv run --frozen python scripts/check.py clients
```

Repeat the second command for `socket_protocol` and `typed_socket`. The last one
checks every committed client for drift. If the generated code changed, tell users to
regenerate in the changelog.

## Pull request checks

| Changed input | Checks |
| --- | --- |
| Smelt policy, root README and AGENTS, all guides in `docs/` | Architecture and lint, including the [document limits](92-architecture-guardrails.md#what-the-policy-expects) |
| Other root or example Markdown, license | Documentation |
| Python test modules | Architecture, lint, types and the Python suite on 3.12 and 3.15. Database integration tests also select PostgreSQL. |
| Client generators | Architecture, lint, types, clients and Python |
| Generated SSE test fixtures | Architecture, lint, types, clients and Python |
| Node manifest or lockfile | Architecture, lint, types, clients and Python |
| Shared library or example code | Architecture, lint, types, clients, Python, PostgreSQL and telemetry |
| Python dependency or release manifests | Shared-code checks plus minimum dependencies and installed wheels |
| Other shared fixtures, CI or unclassified paths | Full matrix |

Mixed changes run the union of their checks. Add the `full-ci` label to request
the full matrix. Pushes to `main` and manual runs always use it.

## Choose tests

- A bug needs one regression test that fails before the fix.
- New behavior needs a success case and its distinct failure cases.
- Documentation, formatting and refactors normally need no new test.

| Level | Covers | Test doubles |
| --- | --- | --- |
| Unit | Isolated behavior | At most one object-targeted patch |
| Integration | Collaboration and resource lifetimes | Real collaborators only |
| Contract | Schemas and APIs that consumers see | Real collaborators only |

Pick the smallest level that shows the failure. Add a second level only for a
different guarantee. Run generated clients instead of comparing their source text,
and remove a test only when its guarantee is covered elsewhere.

A `type: ignore` names its code and reason: `# type: ignore[code]  # Reason.`

## Measure check and test times

Record command timings and Python test reports without changing the selected gates:

```console
uv run --frozen python scripts/check.py all --report-dir dist/checks
uv run --frozen python scripts/benchmark_tests.py --rounds 3 --output dist/benchmarks/before.json
```

The benchmark runs the suite in a fresh process per round and writes its timings
as JSON. Pass extra pytest arguments after `--`.

Use the same selection and cache state before and after an optimization, and
compare medians. Keep application state fresh for each test.

## Verify release artifacts

```console
uv run --locked python scripts/check_distributions.py
uv run --locked python scripts/check_distributions.py --python 3.12 --dependencies minimum
uv run --frozen python scripts/check_telemetry_compatibility.py --python 3.12
uv run --locked python scripts/check_streams_artifacts.py
```

Distribution checks install wheels in fresh environments with current and minimum
dependencies. Installed CLI checks generate and validate real clients.
Reports and dependency inventories go in ignored `dist/`.

Live PostgreSQL contracts run in the CI database job. See [compatibility](25-compatibility.md) for tested scope and
[releases](93-releases.md) for publication requirements.

For applications to run locally, browse the [examples](../examples/README.md).
