from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, fields, replace

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI
from starlette.middleware import Middleware

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.integration import (
    DatabaseIntegration,
    Integration,
    McpIntegration,
    TelemetryIntegration,
    WebRtcIntegration,
    WebSocketSettings,
)
from fastapi_canon.logging import Logging
from fastapi_canon.service import Service

from .background import DEFAULT_GRACE_SECONDS, BackgroundOptions
from .bundle import (
    Bundle,
    ProjectSelection,
    flatten_features,
    normalize_bundles,
    select_bundles,
    selected_feature_names,
)
from .configuration import (
    CompositionConfig,
    OverrideSource,
    composition_service,
    error_options,
    extend_overrides,
    requested_integrations,
    root_factory,
    unique_overrides,
)
from .feature import (
    ErrorOptions,
    Feature,
    shared_connection,
    unique_instances,
    validate_bool,
)
from .runtime import (
    UseCase,
    build_app,
    check_composition,
    run_background_jobs,
    run_use_case,
    standalone_container,
)
from .settings import AppSettings, Inherit, app_services, enabled_kinds


@dataclass(frozen=True, slots=True, init=False)
class Composition(CompositionConfig):
    # smelt: ignore-next[complexity/excess-constructor-parameters] -- keep integration defaults visible to callers
    def __init__(
        self,
        *,
        bundles: Sequence[Bundle] = (),
        features: Sequence[Feature] = (),
        errors: ErrorOptions | None = None,
        service: str | Service | None = None,
        logging: Logging | None = None,
        request_logging: bool = False,
        overrides: Sequence[OverrideSource] = (),
        middleware: Sequence[Middleware] = (),
        outer_middleware: Sequence[Middleware] = (),
        prefix: str = "",
        router_factory: Callable[[], APIRouter] | None = None,
        websocket: WebSocketSettings | None = None,
        database: DatabaseIntegration | None = None,
        telemetry: TelemetryIntegration | None = None,
        mcp: McpIntegration | None = None,
        webrtc: WebRtcIntegration | None = None,
        integrations: Sequence[Integration] = (),
    ) -> None:
        object.__setattr__(self, "service", composition_service(service, logging))
        object.__setattr__(self, "logging", logging)
        validate_bool(request_logging, "request_logging")
        object.__setattr__(self, "request_logging", request_logging)
        groups = normalize_bundles(bundles)
        standalone = tuple(features)
        all_features = flatten_features(groups, standalone)
        object.__setattr__(self, "bundles", groups)
        object.__setattr__(self, "features", standalone)
        object.__setattr__(self, "all_features", all_features)
        object.__setattr__(self, "websocket", websocket)
        shared = shared_connection(all_features, websocket)
        object.__setattr__(self, "shared_websocket", shared)
        settings = AppSettings(
            database=database,
            telemetry=telemetry,
            mcp=mcp,
            webrtc=webrtc,
            integrations=integrations,
        )
        services = app_services(
            settings, requested=requested_integrations(all_features)
        )
        for item in fields(services):
            object.__setattr__(self, item.name, getattr(services, item.name))
        object.__setattr__(self, "errors", error_options(errors))
        object.__setattr__(
            self,
            "router_factory",
            root_factory(prefix=prefix, router_factory=router_factory),
        )
        object.__setattr__(
            self,
            "overrides",
            unique_overrides(overrides),
        )
        object.__setattr__(
            self, "middleware", unique_instances(middleware, Middleware, "middleware")
        )
        object.__setattr__(self, "declared", None)
        object.__setattr__(
            self,
            "outer_middleware",
            unique_instances(outer_middleware, Middleware, "outer_middleware"),
        )

    def build(
        self, app: FastAPI, *, background: bool | BackgroundOptions = True
    ) -> FastAPI:
        return build_app(app, self, background)

    async def run[**Parameters, ResultT](
        self,
        use_case: type[UseCase[Parameters, ResultT]],
        /,
        *args: Parameters.args,
        **kwargs: Parameters.kwargs,
    ) -> ResultT:
        return await run_use_case(self, use_case, *args, **kwargs)

    async def run_background(
        self, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
    ) -> None:
        await run_background_jobs(self, grace_seconds)

    def override(self, *sources: OverrideSource) -> Composition:
        overrides = extend_overrides(self.overrides, sources)
        copy = object.__new__(Composition)
        for name in Composition.__dataclass_fields__:
            object.__setattr__(copy, name, getattr(self, name))
        object.__setattr__(copy, "overrides", overrides)
        return copy

    def for_test(
        self,
        *,
        bundles: Sequence[Bundle | str] = (),
        features: Sequence[Feature | str] = (),
        database: DatabaseIntegration | Inherit | None = Inherit.DEFAULT,
        telemetry: TelemetryIntegration | Inherit | None = Inherit.DEFAULT,
        mcp: McpIntegration | Inherit | None = Inherit.DEFAULT,
        webrtc: WebRtcIntegration | Inherit | None = Inherit.DEFAULT,
        integrations: Sequence[Integration] | Inherit = Inherit.DEFAULT,
    ) -> Composition:
        groups = select_bundles(self.bundles, bundles)
        selected = selected_feature_names(self.all_features, groups, features)
        settings = AppSettings(
            database=self.database if database is Inherit.DEFAULT else database,
            telemetry=self.telemetry if telemetry is Inherit.DEFAULT else telemetry,
            mcp=self.mcp if mcp is Inherit.DEFAULT else mcp,
            webrtc=self.webrtc if webrtc is Inherit.DEFAULT else webrtc,
            integrations=self.integrations
            if integrations is Inherit.DEFAULT
            else integrations,
        )
        services = app_services(settings)
        enabled = enabled_kinds(services.all_integrations)
        projection = ProjectSelection(selected, enabled)
        selection = replace(
            self,
            bundles=tuple(map(projection.bundle, self.bundles)),
            features=tuple(map(projection.feature, self.features)),
            database=services.database,
            telemetry=services.telemetry,
            mcp=services.mcp,
            webrtc=services.webrtc,
            integrations=services.integrations,
        )
        object.__setattr__(
            selection, "declared", self if self.declared is None else self.declared
        )
        return selection

    def container(self) -> AbstractAsyncContextManager[AsyncContainer]:
        return standalone_container(self)

    def check(self, app: FastAPI) -> CheckReport:
        return check_composition(app, self)
