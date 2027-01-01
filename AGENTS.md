# Working on fastapi-canon

Read [VISION.md](VISION.md) and follow `smelt.yml`.

- Work on a branch and open a PR.
- After edits run `uv run --frozen smelt check --changed`. Fix findings without
  weakening rules or adding broad exclusions.
- Run only affected tests with `uv run --frozen pytest <path>`. Keep reusable
  apps in `tests/fixtures/`. Avoid example-based module names. No `examples/` directory.
- Edit generators or templates, never generated files. For `tests/fixtures/sse`
  and `tests/fixtures/sse/agent_runs` run
  `uv run --frozen fastapi-canon generate --config <fixture>/fastapi-canon.toml`.
- Replace APIs without aliases. Document migrations for stricter validation or changed
  public signatures, defaults, wire formats and clients under `### Breaking changes` in `CHANGELOG.md`.
- Keep APIs discoverable through types, exports and CLI help. Update the English
  [quickstart](docs/quickstart.md) or [concepts](docs/concepts.md) only for changed
  workflows or guarantees. No feature guides or API references.
- Validate with `scripts/release.py validate`. Publish only on explicit request.
  Never move tags or replace published artifacts.
