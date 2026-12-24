# Verify the app

Run the relevant `fastapi-canon` commands with the project's import root and targets.

| Question | Command |
| --- | --- |
| Which HTTP routes are installed? | `inspect backend.app:create_app` (add `--websockets` for WebSocket mounts) |
| Are public errors declared? | `check errors src --strict --require-complete` parses source without importing the app |
| Do providers resolve? | `check composition backend.app:composition` |
| Are installed contracts valid? | `check composition --app backend.app:create_app` |

Use `explain <code>` for findings. Exercise routes inside
`with TestClient(create_app()) as client:`. Select features with
`composition.for_test(features=["projects"])` or replace bindings with
`composition.override(FakeProjectProvider)`. Sign a user in with
`composition.override(signed_in.returning(user))`.

For OpenAPI and OpenRPC, use `contracts export`. For Python or TypeScript SDKs,
configure `[codegen]` in `fastapi-canon.toml`, run `generate` and check drift
with `generate --check --diff`. Regenerate clients after contract changes.
