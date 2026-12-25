# Native SSE transports and mixed client generation

You can generate an SSE client for an endpoint that Canon does not serve, such as
a proxy. The generator only needs an OpenAPI 3.2 contract.

## Describe an existing event stream

The [native proxy example](../../../examples/sse/native_proxy.py) declares its
event union through `itemSchema.properties.data.contentSchema` and forwards the
upstream bytes unchanged. Authentication, allowed headers and replay stay in your
application.

```toml
[codegen]
version = 2
app = "examples.sse.native_proxy:app"

[codegen.targets.streams]
transports = ["sse"]
language = "python"
python-http-client = "httpx2"
output = "generated"
package = "proxy_client"
```

Run `uv run fastapi-canon generate`. Without the application, use a
[saved contract](02-codegen.md#use-a-contract-from-another-service).

The declared 200 response must match what the upstream really sends.

## Use a REST generator that needs OpenAPI 3.1

Keep `contracts/openapi.json` as the only contract and derive a private copy for the REST
generator:

```console
uv run python -m examples.sse.rest_codegen contracts/openapi.json build/rest.openapi.json
uv run python -m examples.sse.rest_codegen contracts/openapi.json build/rest.openapi.json --check
```

The [script](../../../examples/sse/rest_codegen.py) lowers the version and turns
each SSE `itemSchema` into a plain `schema`, so the generator still finds the
event models.

- Exclude the SSE operations from the REST client.
- Generate the SSE client from the original contract.
- Write both clients to separate directories.
- Never publish or edit the private copy.

The script handles ordinary REST operations and JSON events. It is not a general
OpenAPI 3.2 downgrade.

[Back to code generation](02-codegen.md)
