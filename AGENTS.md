# Working on fastapi-canon

Read [VISION.md](VISION.md) for scope and [architecture](docs/contributing/architecture.md)
for where code belongs.

- After an edit, run `uv run --frozen smelt check --changed`. Fix Smelt and Ruff
  findings without weakening rules or adding broad exclusions.
- Change generators or templates, then [regenerate clients](docs/contributing/development.md#regenerate-clients).
  Never edit generated files by hand.
- Replace APIs without aliases. Stricter validation and changes to public
  signatures, defaults, wire formats or generated clients require migration
  steps under `### Breaking changes` in `CHANGELOG.md`.
- [Choose tests](docs/contributing/development.md#choose-tests) and run only affected
  tests with `uv run --frozen pytest <path>`.
- Update the existing guide in English for the current checkout. Show code instead of
  prose and stay within the [documentation limits](docs/contributing/guardrails.md#documentation).
  Skip version labels, history, commit hashes, rationale and internals.
- Keep usage snippets in `docs/` and reusable test apps in `tests/fixtures/`.
  Do not add an `examples/` directory or name modules after examples.
- Work on a branch and open a PR. [Publish](docs/contributing/releases.md) only on explicit
  request. Never move tags or replace published artifacts.
