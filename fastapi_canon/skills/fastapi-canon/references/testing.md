# Testing

- Unit-test services with a small fake port; test routes, DI and transactions
  against the real app (`with TestClient(create_app()) as client:`), no mocks.
- Assert status, body, `application/problem+json` with `code`, and OpenAPI IDs.
- Replace bindings with `Composition(..., overrides=[TestProvider])`.

## Check errors and composition

- `fastapi-canon check errors src --strict --require-complete` checks source
  declarations without importing the app. Follow the trace for undeclared
  (`CAN001`), unmapped (`CAN002`) and unresolved (`CAN003`) errors.
  Run `fastapi-canon explain <code>` for details.
- `fastapi-canon check composition --app backend.app:create_app` checks installed
  routes and contracts. Pass an app or a synchronous factory that takes no arguments.
- `fastapi-canon check composition backend.app:composition` checks provider
  wiring on a fresh app.

Guide: [error checking](https://github.com/mathisarends/fastapi-canon/blob/main/docs/07-error-checking.md).
