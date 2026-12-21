# Working on fastapi-canon

Read [VISION.md](VISION.md) for scope and [architecture](docs/91-architecture.md)
for where code belongs.

- Before coding, run `uv run --frozen smelt context <path>`. Fix Smelt and Ruff
  findings without weakening rules or adding broad exclusions.
- Change generators or templates, then [regenerate clients](docs/90-contributing.md#regenerate-clients).
  Never edit generated files by hand.
- Replace APIs without aliases. Stricter validation and changes to public
  signatures, defaults, wire formats or generated clients require migration
  steps under `### Breaking changes` in `CHANGELOG.md`.
- [Choose tests](docs/90-contributing.md#choose-tests) and run only affected
  tests with `uv run --frozen pytest <path>`.
- Update the existing guide in English for the current checkout. Give the task,
  one example and essential steps. Skip version labels, history, rationale and internals.
- Work on a branch and open a PR. [Publish](docs/93-releases.md) only on explicit
  request. Never move tags or replace published artifacts.
