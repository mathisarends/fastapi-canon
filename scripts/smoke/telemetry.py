import importlib.util
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient


def _main() -> None:
    selected = set(sys.argv[1:])
    _observation_check(enabled="--otel" in selected)
    _resource_telemetry_check(selected)


def _resource_telemetry_check(selected: set[str]) -> None:
    from fastapi_canon.integrations.opentelemetry import Telemetry

    if "--httpx" in selected:
        import httpx

        from fastapi_canon.integrations.opentelemetry.httpx import instrument_httpx

        def application(_environ, start_response):
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ok"]

        with httpx.Client(
            transport=httpx.WSGITransport(app=application), base_url="http://test"
        ) as client:
            with instrument_httpx(client, Telemetry()):
                assert client.get("/").text == "ok"
            assert not client.is_closed
            assert client.get("/").status_code == 200
    if "--sqlalchemy" in selected:
        from sqlalchemy import create_engine, text

        from fastapi_canon.integrations.opentelemetry.sqlalchemy import (
            instrument_sqlalchemy,
        )

        engine = create_engine("sqlite://")
        try:
            with (
                instrument_sqlalchemy(engine, Telemetry()),
                engine.connect() as connection,
            ):
                assert connection.scalar(text("select 1")) == 1
            with engine.connect() as connection:
                assert connection.scalar(text("select 2")) == 2
        finally:
            engine.dispose()


def _observation_check(*, enabled: bool) -> None:
    from dishka import FromDishka, Provider, Scope, provide
    from dishka.integrations.fastapi import inject

    from fastapi_canon import Application, Feature, Router
    from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry

    global_provider = None
    if enabled:
        from opentelemetry import trace

        if "--otlp" in sys.argv:
            from fastapi_canon import Service
            from fastapi_canon.integrations.opentelemetry import otlp

            with otlp(endpoint="http://localhost:4318")(Service(name="smoke")) as sdk:
                assert sdk.tracer_provider is not None
        else:
            assert importlib.util.find_spec("opentelemetry.sdk") is None
        global_provider = trace.get_tracer_provider()

    class Ping:
        async def __call__(self) -> str:
            return "pong"

    class Dependencies(Provider):
        port = provide(Ping, scope=Scope.REQUEST)

    router = Router()

    @router.get("/observed")
    @inject
    async def observed(port: FromDishka[Ping]) -> str:
        return await port()

    app = Application(
        features=(
            Feature(
                name="observed",
                providers=[Dependencies],
                routers=[router],
                integrations=[Instrumentation(port=Ping)],
            ),
        ),
        integrations=[Telemetry() if enabled else Telemetry.disabled()],
    ).build(FastAPI())
    with TestClient(app) as client:
        assert client.get("/observed").json() == "pong"
    if enabled:
        assert trace.get_tracer_provider() is global_provider
        assert app._telemetry["auto_configure"] is False
    else:
        assert "fastapi_canon.integrations.opentelemetry.ports" not in sys.modules


if __name__ == "__main__":
    _main()
