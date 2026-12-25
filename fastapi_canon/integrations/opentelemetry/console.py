from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import TYPE_CHECKING

from fastapi_canon.errors import MissingDependencyError
from fastapi_canon.service import Service

from .declarations import SdkProviders

if TYPE_CHECKING:
    from opentelemetry.sdk.resources import Resource


def service_resource(service: Service) -> Resource:
    try:
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource  # noqa: PLC0415 -- load the optional dependency only when used
    except ModuleNotFoundError as exc:
        raise MissingDependencyError(
            "service_resource() requires the OpenTelemetry SDK; "
            "install opentelemetry-sdk",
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
    return Resource.create(attributes)


def console() -> Callable[[Service], AbstractContextManager[SdkProviders]]:
    @contextmanager
    def sdk(service: Service) -> Iterator[SdkProviders]:
        try:
            from opentelemetry.sdk.trace import TracerProvider  # noqa: PLC0415 -- load the optional dependency only when used
            from opentelemetry.sdk.trace.export import (  # noqa: PLC0415 -- load the optional dependency only when used
                ConsoleSpanExporter,
                SimpleSpanProcessor,
            )
        except ModuleNotFoundError as exc:
            raise MissingDependencyError(
                "console() requires the OpenTelemetry SDK; install opentelemetry-sdk",
                name=exc.name,
            ) from exc

        provider = TracerProvider(resource=service_resource(service))
        try:
            provider.add_span_processor(
                SimpleSpanProcessor(ConsoleSpanExporter(out=sys.stdout))
            )
            yield SdkProviders(tracer_provider=provider)
        finally:
            provider.shutdown()

    return sdk
