import json

import httpx
import pytest
from fastapi import FastAPI

from fastapi_canon import APIRouter, Composition, Feature, Service
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations import AppIntegrations
from fastapi_canon.integrations.opentelemetry import Telemetry, console


async def test_console_prints_spans_under_the_service_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    router = APIRouter()

    @router.get("/orders")
    async def get_orders() -> str:
        return "ok"

    service = Service(name="orders", version="2.1", environment="test")
    app = Composition(
        service=service,
        features=[Feature(name="orders", routers=[router])],
        integrations=AppIntegrations(telemetry=Telemetry(sdk=console())),
    ).build(FastAPI())

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t"
        ) as client:
            assert (await client.get("/orders")).status_code == 200

    output = capsys.readouterr().out
    decoder = json.JSONDecoder()
    spans = []
    index = 0
    while (start := output.find("{", index)) != -1:
        span, index = decoder.raw_decode(output, start)
        spans.append(span)
    server = next(span for span in spans if span["name"] == "GET /orders")
    attributes = server["resource"]["attributes"]
    assert attributes["service.name"] == "orders"
    assert attributes["service.version"] == "2.1"
    assert attributes["deployment.environment.name"] == "test"
    assert attributes["service.instance.id"] == service.instance_id


def test_console_requires_a_service() -> None:
    with pytest.raises(FeatureConfigurationError, match="service"):
        Composition(
            integrations=AppIntegrations(telemetry=Telemetry(sdk=console()))
        ).build(FastAPI())
