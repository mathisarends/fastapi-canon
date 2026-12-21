import logging
import os
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx2
from dishka import Provider, Scope, provide
from fastapi import FastAPI
from fastapi_canon import APIRouter, Composition, ErrorOptions, Feature, Inject
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from starlette.types import Lifespan

from app.main import FEATURES, configured_database
from app.presentation import health
from app.telemetry_logging import export_python_logs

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
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        with export_python_logs(logs):
            try:
                yield
            finally:
                provider.shutdown()
                logs.shutdown()

    return (
        Telemetry(
            tracer_provider=provider,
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
    app = FastAPI(title="Canon telemetry: tasks", lifespan=lifecycle)
    app.include_router(health.router)
    composition = Composition(
        features=(*FEATURES, _notification_feature(notifier_client)),
        integrations=AppIntegrations(
            database=database if database is not None else configured_database(),
            telemetry=options,
        ),
        request_logging=True,
        errors=ErrorOptions(type_base="https://api.example.test/problems"),
        prefix="/api/v1",
    )
    composition.build(app)
    return app


# smelt: ignore-next[visibility/prefer-private-symbol] -- external API
def create_notifier_app(
    *,
    telemetry: TelemetryFactory = _telemetry,
) -> FastAPI:
    options, lifecycle = telemetry("notifier")
    composition = Composition(
        features=(Feature(name="notifications", routers=(_notifier_router(),)),),
        integrations=AppIntegrations(telemetry=options),
        request_logging=True,
    )
    return composition.build(
        FastAPI(title="Canon telemetry: notifier", lifespan=lifecycle)
    )


def _notifier_router() -> APIRouter:
    router = APIRouter()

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
        integrations=FeatureIntegrations(
            instrumentation=[Instrumentation(port=NotificationGateway)]
        ),
    )


def _notification_router() -> APIRouter:
    router = APIRouter()

    @router.post("/demo/notify")
    async def notify(gateway: Inject[NotificationGateway]) -> dict[str, str]:
        logger.info("Sending notification")
        await gateway.send()
        return {"status": "sent"}

    return router
