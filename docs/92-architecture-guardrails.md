# 92. Architecture and test guardrails

[smelt.yml](../smelt.yml) defines dependency boundaries, source conventions and
test policies. The development lockfile pins `smelt-cli==0.30.0`.
When upgrading Smelt, update the schema URL in the first line of `smelt.yml` too.

## Run the policy

```console
uv run --frozen smelt context fastapi_canon.error.registry
uv run --frozen smelt check --config smelt.yml --changed --fail-on warning
uv run --frozen smelt check --config smelt.yml --fail-on warning
uv run --frozen smelt explain tests/excess-patches
```

The full check runs in CI, `scripts/check.py all` and pre-commit, and fails on
warnings. `--show-hints` adds design hints, `--show-coverage` the source
inventory.

## What the policy expects

`smelt explain <rule>` shows the reason and a fix for each rule. These decisions
are specific to Canon:

**Code**

- Return and store named records instead of `dict[str, Any]`. Use
  `dict[str, JsonValue]` for JSON whose keys Canon does not own.
- Dataclasses are `frozen` with `slots`. Live state belongs in ordinary classes.
- Constructors take at most ten parameters. Parameters after the third are
  keyword-only.
- Write `StrEnum` values as string literals, because they are wire values.
- Exception types end in `Error` and live in a module named `errors`.
- Give every broad `except` a `# noqa: BLE001 -- reason`.

**Layout**

- Only package facades (`__init__.py`) define `__all__` and re-export names.
- Source has no comments. Only interfaces and text that a tool reads, such as
  Pydantic models and CLI entry points, have docstrings.
- Keep application factories in the deployment entry point.
- YAML files use `.yml`, and Compose files are named `compose`.

**Routes and tests**

- Plain FastAPI routes declare `operation_id`, `status_code` and
  `response_model`. An empty 204 uses `response=CanonResponse.empty()`.
- Tests wait for events instead of sleeping, and use bounded waits.
- Tests that mirror a module may import its internals. All others use documented
  imports.
- Name container cases with `pytest.param(..., id="blank-reason")`.

**Documentation**

| Limit | Scope | Checked by |
| --- | --- | --- |
| 400 words | `AGENTS.md` | Smelt |
| 600 words | `README.md` | Smelt |
| 1,200 words | Learning-path guides (`01`–`19`) and `docs/integrations/` | Smelt |
| 1,500 words | Other pages, except the upgrade and release records | Smelt |
| 50 words | Each paragraph and list item in `docs/` | `scripts/check_documentation.py` |

The limits count examples, but the paragraph limit skips code and tables. Cut
text to meet them. Do not split a paragraph that nobody needs.

## Change the policy

Use Smelt for architecture and source conventions. Use Ruff for lint and
formatting. Read [architecture](91-architecture.md) before changing package roles
or test structure.

Fix a finding, or document a narrow exception beside the code. Do not add debt
baselines, broad exclusions or weaker rules. Unused suppressions fail.

Every suppression and every test skip needs a reason: ` -- reason` after `noqa`
and Smelt directives, `  # reason` after mypy and pylint directives.

## Upgrade Smelt

Pin the latest stable `smelt-cli` in the development group and refresh the lockfile.
Regenerate the editor schema as UTF-8. Review the
[rule catalog](https://github.com/mathisarends/smelt/blob/v0.30.0/docs/rules/README.md)
and the [upgrade guide](https://github.com/mathisarends/smelt/blob/v0.30.0/docs/upgrading.md),
then run the full policy before adopting new rules.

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
