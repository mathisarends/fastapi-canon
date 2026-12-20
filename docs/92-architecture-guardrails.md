# 92. Architecture and test guardrails

[smelt.yml](../smelt.yml) defines dependency boundaries, source conventions and
test policies. The development lockfile pins `smelt-cli==0.30.0`.
[.smelt.schema.json](../.smelt.schema.json) provides editor completion.

## Run the policy

```console
uv run --frozen smelt context fastapi_canon.error.registry
uv run --frozen smelt check --config smelt.yml --changed --fail-on warning
uv run --frozen smelt check --config smelt.yml --fail-on warning
uv run --frozen smelt explain tests/excess-patches
```

The full check runs in CI, `scripts/check.py all` and pre-commit.
The gate fails on warnings and errors. Use `--show-coverage` for the source
inventory and `--show-hints` for design reviews such as facade ownership,
discriminators, provider registrations and callable operations.
Changed-file checks still enforce complete coverage. Limit the README to
600 words and each learning-path guide to 1,500 words, including examples.

Keep application factories at the deployment entry point. Put reusable logic
in modules that can be imported without bootstrapping the app.
Review modules with more than 20 direct project imports, constructor branches
or many private definitions. Keep comprehensions to two `for` clauses and one
plain filter. Name call results and constructed objects before passing them on
or calling their methods. Dispatch on three or more types with `match`, and
build optional dictionary fields with explicit branches. Split conditions with
more than five terms or more than one switch between `and` and `or` per path.
Use `if` and `else` when a function ends with a choice between two actions.
Review embedded lookup tables and repeated numeric factors for a shared name.

Return and store named records (dataclasses, Pydantic models or `TypedDict`)
instead of `dict[str, Any]`, and `dict[str, JsonValue]` for JSON whose keys Canon
does not own. Give a public document or foreign mapping an inline exception.
Name shared mapping keys with a type alias. Store values that change together
in one record per key. Name inputs before unpacking them with `*`.
Plain FastAPI routes declare `operation_id`, `status_code` and `response_model`;
Canon routes may infer them. Declare an empty 204 with
`response=CanonResponse.empty()` instead of returning a `Response`.
Tests wait for events instead of sleeping or polling and assert deadlines, not
durations.

Keep library `__all__` lists in package facades (`__init__.py`). Re-export
through the immediate subpackage's facade; do not add modules that only forward
names.

Source has no comments: names and types state the contract. Only interfaces
(Protocols and abstract methods) and docstring readers such as Pydantic models,
CLI entry points and RPC handler summaries keep docstrings. Tool directives
carry a reason.

The visibility rules check implementation functions, constants and attributes,
including APIs used only by tests. Private literal class constants belong at
module scope. Place literal constants before definitions and bind
`logging.getLogger(__name__)` to `logger`.
Repository-owned YAML uses `.yml`, and Compose files use
`compose` as their basename. pnpm and the agent skill retain their required
filenames.

Declare `StrEnum` members with explicit string literals. Their wire and public
values must remain visible and independent of Python member names; do not use
`auto()` for these enums.

Name tuple fields with a `NamedTuple` or frozen dataclass, and make parameters
after the third keyword-only. Constructors take at most ten parameters.
Framework callbacks and public signatures keep their shape with a reasoned
suppression.

Inspect falsy inputs and dependency lifetimes before changing behavior. Record
breaking API changes with migration steps in the changelog.

Give every broad `except` a `# noqa: BLE001 -- reason`. Name numeric durations
with their unit and repeated waits with their purpose. Review mutable fields in
frozen records, parallel sequence fields and repeated immutable lookup sets. Use
explicit branches for nested conditional expressions. Reference-service schemas
and database models inherit its configured project bases; its routers import
wire models from `schemas.py` and error values from `errors.py`.

Use `Error` as the suffix for exception types that signal errors and `errors`
as the module name. Read attributes directly when the declared type guarantees
them. Review recurring parameter groups for a shared value object.

Dataclasses hold values: require `frozen` and `slots`, with `kw_only` for codegen
configuration and result objects. Records with cached properties retain their
instance dictionary. Keep accumulation, caches and live lifecycle state in
ordinary classes; return immutable snapshots when reporting completed work.

## Change the policy

Use Smelt for architecture and source conventions. Use Ruff for lint and
formatting. Read [architecture](91-architecture.md) before changing package roles
or test structure.

Fix a finding or document a narrow, concrete exception beside the affected code.
Do not add debt baselines, broad exclusions or weaker rules to pass checks.
Unused suppressions fail. Every `noqa`, `type: ignore` and `pylint: disable`
and every test skip or xfail needs a reason: ` -- reason` after `noqa` and
Smelt directives, `  # reason` after mypy and pylint directives. Shared exports must have a consumer
contract.

Tests must assert observable outcomes, use bounded waits and subprocesses, and
avoid private production access. Integration and contract tests prohibit mocks;
unit tests normally allow one object-targeted patch and give collaborator mocks
a `spec`. A local fixture needs a name distinct from its `conftest.py` fixtures.
The configuration records the few existing exceptions and their reasons.

Name container cases with `pytest.param(..., id="blank-reason")` and pass
expected values as parameters. Give each independent expected exception its own
case, and assert membership on the observed values instead of inside `any()`.

Tests that mirror a Canon module may import that package's internals. All other
tests use documented imports.

## Upgrade Smelt

Pin the latest stable `smelt-cli` in the development group and refresh the lockfile.
Regenerate the editor schema as UTF-8 and review the
[upstream rule catalog](https://github.com/mathisarends/smelt/blob/v0.30.0/docs/rules/README.md)
and [upgrade guide](https://github.com/mathisarends/smelt/blob/v0.30.0/docs/upgrading.md).
Run the full policy and inspect new findings before adopting rules.
Keep suppressions and exclusions tied to actual contracts.

The official Smelt skill for the pinned release is checked in under
`.agents/skills/smelt`; `smelt explain` shows the rule references offline.
Refresh the skill with every Smelt upgrade:

```console
uv run --frozen smelt skill install --force
uv run --frozen smelt rules --unconfigured --counts
```

Do not edit the installed skill; keep Canon-specific policy in `smelt.yml` and
repository instructions.

See [contributing](90-contributing.md) for the remaining checks.
