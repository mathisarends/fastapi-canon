import sys
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi_canon.errors import MissingDependencyError
from fastapi_canon.service import Service

from .declarations import (
    SdkProviders,
    ServiceSdk,
)


def console() -> ServiceSdk:
    @contextmanager
    def sdk(service: Service) -> Iterator[SdkProviders]:
        try:
            from opentelemetry.sdk.resources import SERVICE_NAME, Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import (
                ConsoleSpanExporter,
                SimpleSpanProcessor,
            )
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "console() requires the OpenTelemetry SDK; install opentelemetry-sdk",
                name=exc.name,
            ) from exc

        attributes = {
            SERVICE_NAME: service.name,
            "service.instance.id": service.instance_id,
        }
        if service.version is not None:
            attributes["service.version"] = service.version
        if service.environment is not None:
            attributes["deployment.environment.name"] = service.environment
        provider = TracerProvider(resource=Resource.create(attributes))
        try:
            provider.add_span_processor(
                SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stdout))
            )
            yield SdkProviders(tracer_provider=provider)
        finally:
            provider.shutdown()

    return ServiceSdk(sdk)
