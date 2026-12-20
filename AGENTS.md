# Working on fastapi-canon

`fastapi_canon/` is the library: one distribution, one version.
[Architecture](docs/91-architecture.md) explains where code belongs.

## Code

- Before you write, run `uv run --frozen smelt context <path>`. It prints the rules
  for that path.
- Fix Smelt and Ruff findings. Do not weaken a rule or add a broad exclusion.
- Never edit generated clients. Change the generator or its templates, then
  [regenerate them](docs/90-contributing.md#regenerate-clients).
- Replace an API instead of keeping an alias. Public signatures, defaults, stricter
  validation, wire formats and generated clients all count as breaking. Add migration
  steps under `### Breaking changes` in `CHANGELOG.md`.

## Tests

- Run only the tests for what you touched, for example
  `uv run --frozen pytest tests/unit/error`. The commit hook lints, and CI runs the
  full suite.
- A bug needs one regression test that fails before the fix. A feature needs its
  success case and its distinct failures. Docs and refactors need no new tests.
- Test each guarantee once, at the lowest level that can show it.

## Docs

- Write in English for people who use Canon: the task, one example, then only what
  they need to act. Leave out internals, rationale and history.
- Guides describe the current checkout, without version labels. Update the affected
  page instead of adding one.

## Git and releases

- Work on a branch and open a pull request.
- Publish only when explicitly asked, and follow [releases](docs/93-releases.md).
  Never move a tag or replace a published artifact.
