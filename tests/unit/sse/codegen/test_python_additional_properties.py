import importlib

import pytest
from fastapi_canon.sse.codegen import build_ir, generate_python
from pydantic import ConfigDict, TypeAdapter, ValidationError, create_model
from tests.unit.sse.codegen.helpers import (
    event_document,
    load_models,
    load_package,
    schema_contract,
)


def named_schema(**policy):
    return {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
        **policy,
    }


@pytest.mark.parametrize(
    ("schema", "dumped"),
    [
        (named_schema(), {"name": "ok"}),
        (named_schema(additionalProperties=True), {"name": "ok", "extra": 123}),
        (
            named_schema(additionalProperties={"type": "integer"}),
            {"name": "ok", "extra": 123},
        ),
    ],
    ids=["omitted", "allowed", "typed"],
)
def test_additional_properties_policies_keep_or_drop_extras(tmp_path, schema, dumped):
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        parsed = TypeAdapter(models.EventsEvent).validate_python(
            {"name": "ok", "extra": 123}
        )
    assert parsed.model_dump() == dumped


@pytest.mark.parametrize(
    ("schema", "payload"),
    [
        (named_schema(additionalProperties=False), {"name": "ok", "extra": 123}),
        (
            named_schema(additionalProperties={"type": "integer"}),
            {"name": "ok", "extra": "bad"},
        ),
    ],
    ids=["forbidden", "typed"],
)
def test_additional_properties_policies_reject_invalid_extras(
    tmp_path, schema, payload
):
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        adapter = TypeAdapter(models.EventsEvent)
        with pytest.raises(ValidationError):
            adapter.validate_python(payload)


@pytest.mark.parametrize("backend", ["httpx", "httpx2"])
async def test_source_forbid_policy_reaches_request_validation_and_stream_errors(
    tmp_path, backend
):
    source = create_model(
        "Event", __config__=ConfigDict(extra="forbid"), name=(str, ...)
    )
    document = event_document(source)
    operation = document["paths"]["/events"].pop("get")
    document["paths"]["/events"]["post"] = operation
    operation["requestBody"] = {
        "required": True,
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/Event"}}
        },
    }
    http = importlib.import_module(backend)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.content == b'{"name":"ok"}'
        return http.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content='data: {"name":"ok","extra":1}\n\n',
        )

    with load_package(
        tmp_path, generate_python(build_ir(document), http_client=backend)
    ) as sdk:
        with pytest.raises(ValidationError):
            sdk.models.Event.model_validate({"name": "ok", "extra": 1})
        async with (
            http.AsyncClient(transport=http.MockTransport(handler)) as native,
            sdk.Client("http://example.test", http_client=native) as client,
        ):
            with pytest.raises(ValidationError):
                client.streams.events(body={"name": "ok", "extra": 1})
            assert requests == []
            with pytest.raises(sdk.EventStreamParseError):
                _ = [
                    event
                    async for event in client.streams.events(
                        body=sdk.models.Event(name="ok")
                    )
                ]
            assert len(requests) == 1
