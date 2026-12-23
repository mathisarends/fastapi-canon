# 92. Architecture and test guardrails

[smelt.yml](../smelt.yml) extends the House Policy that ships with Smelt and adds
Canon's layers, packages, document limits and test layout. The development
lockfile pins `smelt-cli==0.33.0`.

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
- Constructors take at most eight parameters, or ten in `fastapi_canon.composition`.
  Parameters after the third are keyword-only.
- `Feature` and `Composition` declare independent, keyword-only settings.
  Their constructors are exempt from the count limit so editors, type checkers
  and `inspect.signature()` see each setting and its default directly.
- Raise a subclass of `CanonError` or `TypeError`. Bad configuration raises a
  `ConfigurationError`.
- Import sibling modules relatively and everything else absolutely. Import other
  packages through their facade.
- Decide on a type with `match`, not with a chain of `isinstance` checks.
- Write `StrEnum` values as string literals, because they are wire values.
- Exception types end in `Error` and live in a module named `errors`.
- Give every broad `except` a `# noqa: BLE001 -- reason`.

**Layout**

- Only package facades (`__init__.py`) define `__all__` and re-export names.
- Source has no comments. Only protocols and abstract classes have docstrings.
- Module names have at most two parts and do not repeat their package.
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
| 250 words | `AGENTS.md` and Markdown in `fastapi_canon/` | Smelt |
| 400 words | `VISION.md` | Smelt |
| 600 words | `README.md` | Smelt |
| 1,000 words | Example READMEs | Smelt |
| 1,200 words | Learning-path guides (`01`–`19`) and `docs/integrations/` | Smelt |
| 1,500 words | Reference and contributor pages | Smelt |
| 3,500 words | `docs/24-upgrading.md` | Smelt |
| 50 words | Each paragraph and list item | Smelt and `scripts/check_documentation.py` |

The limits count examples, but the paragraph limit skips code and tables. Cut
text to meet them. Do not split a paragraph that nobody needs. Give every new
page a budget in `smelt.yml`.

## Change the policy

Use Smelt for architecture and source conventions. Use Ruff for lint and
formatting. Read [architecture](91-architecture.md) before changing package roles
or test structure.

Fix a finding, or document a narrow exception beside the code. Do not add debt
baselines, broad exclusions or weaker rules. Unused suppressions fail.

Every suppression and every test skip needs a reason: ` -- reason` after `noqa`
and Smelt directives, `  # reason` after mypy and pylint directives.

## Upgrade Smelt

Pin the latest stable `smelt-cli` in the development group, refresh the lockfile
and update the schema URL in the first line of `smelt.yml`. Review the
[rule catalog](https://github.com/mathisarends/smelt/blob/v0.33.0/docs/rules/README.md)
and the [upgrade guide](https://github.com/mathisarends/smelt/blob/v0.33.0/docs/upgrading.md),
then run the full policy. Remove settings that the House Policy now covers.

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
