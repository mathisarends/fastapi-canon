import logging
import os
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx2
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter  # noqa: PLC2701 -- the log SDK is public only here
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider  # noqa: PLC2701 -- the log SDK is public only here
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor  # noqa: PLC2701 -- the log SDK is public only here
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from starlette.types import Lifespan

from fastapi_canon import Composition, Feature, Inject, Router
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.opentelemetry import SdkProviders, Telemetry

from .main import composition, create_app
from .telemetry_logging import export_python_logs

logger = logging.getLogger(__name__)

type TelemetryFactory = Callable[[str], tuple[Telemetry, Lifespan[FastAPI]]]
type NotifierClientFactory = Callable[[], httpx2.AsyncClient]


def _telemetry(name: str) -> tuple[Telemetry, Lifespan[FastAPI]]:
    resource = Resource.create({"service.name": name})
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(1.0)),
    )
    logs = LoggerProvider(resource=resource)
    logs.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(
                endpoint=os.getenv(
                    "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
                    "http://localhost:4318/v1/logs",
                )
            )
        )
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=os.getenv(
                    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                    "http://localhost:4318/v1/traces",
                ),
            )
        )
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        with export_python_logs(logs):
            try:
                yield
            finally:
                provider.shutdown()
                logs.shutdown()

    return (
        Telemetry(
            sdk=SdkProviders(tracer_provider=provider),
            metrics=False,
            logs=False,
            exclude=lambda scope: scope["path"] in {"/health", "/ready"},
        ),
        lifespan,
    )


class NotificationGateway(ABC):
    @abstractmethod
    async def send(self) -> None:
        """Notify the downstream service."""


class HttpNotificationGateway(NotificationGateway):
    def __init__(self, client: httpx2.AsyncClient) -> None:
        self.client = client

    async def send(self) -> None:
        response = await self.client.post("/notifications")
        response.raise_for_status()


def _notifier_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        base_url=os.getenv("NOTIFIER_URL", "http://localhost:8001")
    )


def create_tasks_app(  # smelt: ignore[visibility/prefer-private-symbol] -- external API
    *,
    database: Database | None = None,
    telemetry: TelemetryFactory = _telemetry,
    notifier_client: NotifierClientFactory = _notifier_client,
) -> FastAPI:
    options, lifecycle = telemetry("tasks")
    plan = replace(
        composition,
        features=(*composition.features, _notification_feature(notifier_client)),
        database=database if database is not None else composition.database,
        telemetry=options,
        request_logging=True,
    )
    return create_app(plan, title="Canon telemetry: tasks", lifespan=lifecycle)


# smelt: ignore-next[visibility/prefer-private-symbol] -- external API
def create_notifier_app(
    *,
    telemetry: TelemetryFactory = _telemetry,
) -> FastAPI:
    options, lifecycle = telemetry("notifier")
    notifier = Composition(
        features=(Feature(name="notifications", routers=(_notifier_router(),)),),
        telemetry=options,
        request_logging=True,
    )
    return notifier.build(
        FastAPI(title="Canon telemetry: notifier", lifespan=lifecycle)
    )


def _notifier_router() -> Router:
    router = Router()

    @router.post("/notifications")
    async def notify() -> dict[str, str]:
        logger.info("Notification received")
        return {"status": "received"}

    return router


def _notification_feature(notifier_client: NotifierClientFactory) -> Feature:
    class NotifierProvider(Provider):
        @provide(scope=Scope.APP)
        async def client(self) -> AsyncIterator[httpx2.AsyncClient]:
            async with notifier_client() as client:
                yield client

        gateway = provide(
            HttpNotificationGateway, provides=NotificationGateway, scope=Scope.REQUEST
        )

    return Feature(
        name="notifications",
        routers=(_notification_router(),),
        providers=(NotifierProvider,),
        instrumentation=[NotificationGateway],
    )


def _notification_router() -> Router:
    router = Router()

    @router.post("/demo/notify")
    async def notify(gateway: Inject[NotificationGateway]) -> dict[str, str]:
        logger.info("Sending notification")
        await gateway.send()
        return {"status": "sent"}

    return router
