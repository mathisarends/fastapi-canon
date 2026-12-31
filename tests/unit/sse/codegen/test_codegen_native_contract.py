from copy import deepcopy

import httpx

from fastapi_canon.codegen.openapi import export_schema, validate_contract
from fastapi_canon.sse.codegen import build_ir, generate_python
from tests.fixtures.sse.native_proxy import create_app


def test_native_contract_exposes_discriminated_json_event_models():
    app = create_app()
    authoritative = export_schema(app)
    before = deepcopy(authoritative)
    generated = generate_python(build_ir(authoritative))
    assert "class Started" in generated["models.py"]
    assert "pattern='^run_" in generated["models.py"]
    validate_contract(authoritative)
    assert authoritative == before and authoritative["openapi"] == "3.2.0"
    media = authoritative["paths"]["/runs/{run_id}/events"]["get"]["responses"]["200"][
        "content"
    ]["text/event-stream"]
    data = media["itemSchema"]["properties"]["data"]
    assert data["contentMediaType"] == "application/json"
    assert data["contentSchema"]["discriminator"]["propertyName"] == "type"


async def test_native_proxy_preserves_bytes_status_and_closes_upstream():
    app = create_app()
    raw = b': keepalive\r\ndata: {"type":"future"}\r\n\r\n'
    responses = []

    def upstream(request):
        response = httpx.Response(
            202,
            stream=httpx.ByteStream(raw),
            headers={"content-type": "text/event-stream"},
        )
        responses.append(response)
        return response

    async with (
        httpx.AsyncClient(
            transport=httpx.MockTransport(upstream), base_url="https://upstream.test"
        ) as native,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client,
    ):
        app.state.upstream = native
        response = await client.get("/runs/run_abc/events")
    assert response.status_code == 202
    assert response.content == raw
    assert responses[0].is_closed
