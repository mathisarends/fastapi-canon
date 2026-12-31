# Guardrails

[smelt.yml](../../smelt.yml) extends the shared [Smelt Policy](../../.smelt/base.yml). Every
finding fails CI.

## Run the policy

```console
uv run --frozen smelt check --changed
uv run --frozen python scripts/check.py lint
uv run --frozen smelt explain tests/excess-patches
```

## What the policy expects

`smelt explain <rule>` shows the reason and the fix.
The `lint` gate checks the documentation, the policy files, Ruff and Smelt.

| Instead of | Write |
| --- | --- |
| `dict[str, Any]` | A named record, or `dict[str, JsonValue]` for foreign JSON |
| `@dataclass` | `@dataclass(frozen=True, slots=True)` |
| `raise ValueError(...)` | A `CanonError` subclass or `TypeError` |
| A chain of `isinstance` checks | `match` |
| `except Exception:` | The same with `# noqa: BLE001 -- reason` |
| Comments and docstrings | A better name. Only protocols and abstract classes have docstrings. |
| `asyncio.sleep()` in a test | A bounded wait for an event |
| An unnamed container case | `pytest.param(..., id="blank-reason")` |

## Documentation

Show code. Describe the current checkout, never its history.

| Limit | Scope | Checked by |
| --- | --- | --- |
| 250 words of prose | Each page in `docs/`. Code and tables are free. | `check_documentation.py` |
| 20 words | Each table cell in `docs/` | `check_documentation.py` |
| No commits or CI runs | `docs/` | `check_documentation.py` |
| 50 words | Each paragraph and list item | `check_documentation.py` |
| Total words without code | Every Markdown file | `docs.prose_budgets` in `smelt.yml` |
| Listed files only | Every Markdown file | `docs.allow` in `smelt.yml` |

Cut text to meet a limit. Never raise it. A new page covers a new capability, and its name
says which one.

## Change the policy

Fix a finding or document a narrow exception beside the code. Never add debt baselines,
broad exclusions or weaker rules. Every suppression and test skip needs a reason.

## Upgrade Smelt

1. Pin `smelt-cli` in `pyproject.toml` and run `uv lock`.
2. Follow the [Smelt upgrade guide](https://github.com/mathisarends/smelt/blob/v0.42.0/docs/upgrading.md).
3. Refresh the managed files and remove settings that repeat the policy:

```console
uv run --frozen smelt policy sync
uv run --frozen smelt config migrate --write
uv run --frozen smelt extensions sync
uv run --frozen smelt skill install --force
uv run --frozen smelt policy check --active
```

Never edit `.smelt/base.yml` or `.agents/skills/smelt` by hand. Keep Canon's rules in
`smelt.yml` and shared Ruff settings in `.smelt/ruff.toml`.
