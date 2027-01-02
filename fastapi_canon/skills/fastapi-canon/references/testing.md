# Verify the app

Run the relevant `fastapi-canon` commands with the project's import root and targets.

| Question | Command |
| --- | --- |
| Which operations and connections are installed? | `inspect --app backend.app:create_app` |
| Are public errors declared? | `check errors src --fail-on warning --require-complete` parses source without importing the app |
| Do providers resolve, are contracts valid? | `check composition`, or `--app backend.app:app` for one process |
| Did I forget to install a router or feature? | Set `require-installed = ["backend.features"]` under `[checks.composition]`, then run `check composition` |
| Is an operation public by accident? | Set `require-gates = true` there. Open one with `requires=public`. List routes added on the FastAPI app under `public-operations` |

Use `explain <code>` for findings. Exercise routes inside
`with TestClient(application.build()) as client:`. Select features with
`application.for_test(features=["projects"])` or replace bindings with
`application.override(FakeProjectProvider)`. Sign a user in with
`application.override(signed_in.returning(user))`.

For OpenAPI and OpenRPC, use `contracts export`. For Python or TypeScript SDKs,
configure `[codegen]` in `fastapi-canon.toml`, run `generate` and check drift
with `generate --check --diff`. Regenerate clients after contract changes.

For the dotenv template, run `settings export` after changing settings and
`settings export --check --diff` in CI. `targets` defaults to `app` and `workers`.

```toml
[settings]
targets = ["app:application", "app:worker"]
output = ".env.example"
```
