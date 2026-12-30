# Verify the app

Run the relevant `fastapi-canon` commands with the project's import root and targets.

| Question | Command |
| --- | --- |
| Which operations and connections are installed? | `inspect --app backend.app:create_app` |
| Are public errors declared? | `check errors src --fail-on warning --require-complete` parses source without importing the app |
| Do providers resolve? | `check composition --composition backend.app:composition` |
| Are installed contracts valid? | `check composition --app backend.app:create_app` |
| Did I forget to install a router or feature? | Set `require-installed = ["backend.features"]` under `[checks.composition]`, then run `check composition` |

Use `explain <code>` for findings. Exercise routes inside
`with TestClient(create_app()) as client:`. Select features with
`composition.for_test(features=["projects"])` or replace bindings with
`composition.override(FakeProjectProvider)`. Sign a user in with
`composition.override(signed_in.returning(user))`.

For OpenAPI and OpenRPC, use `contracts export`. For Python or TypeScript SDKs,
configure `[codegen]` in `fastapi-canon.toml`, run `generate` and check drift
with `generate --check --diff`. Regenerate clients after contract changes.
