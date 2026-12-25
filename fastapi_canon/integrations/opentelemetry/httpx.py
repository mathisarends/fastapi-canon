from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from fastapi_canon.errors import FeatureConfigurationError, MissingDependencyError

from .declarations import Telemetry, sdk_providers
from .resources import (
    claim_resource,
    is_claimed,
)

if TYPE_CHECKING:
    from opentelemetry.trace import TracerProvider


@contextmanager
def instrument_httpx[T](
    client: T, telemetry: Telemetry, *, capture_url: bool = False
) -> Iterator[T]:
    if not telemetry.tracing and not telemetry.metrics:
        yield client
        return
    from opentelemetry.metrics import NoOpMeterProvider  # noqa: PLC0415 -- load the optional dependency only when used
    from opentelemetry.trace import NoOpTracerProvider  # noqa: PLC0415 -- load the optional dependency only when used

    from .httpx_tracing import (  # noqa: PLC0415 -- load the optional dependency only when used
        HttpInstrumentationProvider,
    )

    adapter = import_module("opentelemetry.instrumentation.httpx")
    instrumentor = None
    for module_name, instrumentor_name in (
        ("httpx", "HTTPXClientInstrumentor"),
        ("httpx2", "HTTPX2ClientInstrumentor"),
    ):
        try:
            module = import_module(module_name)
        except ModuleNotFoundError as error:
            if error.name != module_name:
                raise
            continue
        if isinstance(client, (module.Client, module.AsyncClient)):
            instrumentor = getattr(adapter, instrumentor_name)
            break
    if instrumentor is None:
        raise FeatureConfigurationError(
            "instrument_httpx requires an HTTPX or HTTPX2 client"
        )
    if getattr(client, "_is_instrumented_by_opentelemetry", False):
        raise FeatureConfigurationError("the HTTP client is already instrumented")
    providers = sdk_providers(telemetry)
    provider: TracerProvider = (
        HttpInstrumentationProvider(providers.tracer_provider, capture_url=capture_url)
        if telemetry.tracing
        else NoOpTracerProvider()
    )
    meter_provider = (
        providers.meter_provider if telemetry.metrics else NoOpMeterProvider()
    )
    with claim_resource(client):
        try:
            instrumentor.instrument_client(
                client, tracer_provider=provider, meter_provider=meter_provider
            )
            yield client
        finally:
            instrumentor.uninstrument_client(client)


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpxClients:
    capture_url: bool = False

    def __post_init__(self) -> None:
        if find_spec("opentelemetry.instrumentation.httpx") is None:
            raise MissingDependencyError(
                "HttpxClients requires fastapi-canon[otel-httpx]",
                name="opentelemetry.instrumentation.httpx",
            )

    def accepts(self, provided: type[Any]) -> bool:
        return any(
            cls.__module__.partition(".")[0] in {"httpx", "httpx2"}
            and cls.__qualname__ in {"Client", "AsyncClient"}
            for cls in provided.__mro__
        )

    def instrument(
        self, resource: Any, telemetry: Telemetry
    ) -> AbstractContextManager[object]:
        if is_claimed(resource) or getattr(
            resource, "_is_instrumented_by_opentelemetry", False
        ):
            return nullcontext(resource)
        return instrument_httpx(resource, telemetry, capture_url=self.capture_url)
