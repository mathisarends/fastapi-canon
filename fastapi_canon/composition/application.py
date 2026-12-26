from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, fields, replace
from functools import partial

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI
from starlette.middleware import Middleware

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.integration import Integration
from fastapi_canon.service import Service

from .background import DEFAULT_GRACE_SECONDS, Background
from .bundle import (
    Bundle,
    ProjectFeature,
    flatten_features,
    normalize_bundles,
    project_bundle,
    select_bundles,
    selected_feature_names,
)
from .configuration import (
    CompositionConfig,
    Derivation,
    OverrideSource,
    composition_service,
    error_options,
    extend_overrides,
    named_groups,
    reject_transports,
    requested_integrations,
    root_factory,
    worker_service,
)
from .feature import (
    ErrorOptions,
    Feature,
    feature_for_worker,
    shared_connection,
    unique_instances,
    validate_bool,
)
from .inputs import Database, Logging, Mcp, Telemetry, WebRTC, WebSocket
from .runtime import (
    UseCase,
    build_app,
    check_composition,
    run_use_case,
    standalone_container,
)
from .settings import AppSettings, Inherit, app_services, enabled_kinds

_NOT_DERIVED = Derivation()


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
        middleware: Sequence[Middleware] = (),
        outer_middleware: Sequence[Middleware] = (),
        prefix: str = "",
        router_factory: Callable[[], APIRouter] | None = None,
        websocket: WebSocket | None = None,
        database: Database | None = None,
        telemetry: Telemetry | None = None,
        mcp: Mcp | None = None,
        webrtc: WebRTC | None = None,
        integrations: Sequence[Integration] = (),
        _derivation: Derivation = _NOT_DERIVED,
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
        object.__setattr__(self, "_derivation", _derivation)
        object.__setattr__(
            self, "middleware", unique_instances(middleware, Middleware, "middleware")
        )
        object.__setattr__(
            self,
            "outer_middleware",
            unique_instances(outer_middleware, Middleware, "outer_middleware"),
        )

    def build(
        self,
        app: FastAPI,
        *,
        jobs: bool | Sequence[Background] = True,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
    ) -> FastAPI:
        return build_app(app, self, jobs=jobs, grace_seconds=grace_seconds)

    async def run[**Parameters, ResultT](
        self,
        use_case: type[UseCase[Parameters, ResultT]],
        /,
        *args: Parameters.args,
        **kwargs: Parameters.kwargs,
    ) -> ResultT:
        return await run_use_case(self, use_case, *args, **kwargs)

    def worker(
        self, service: str | Service, *, jobs: Sequence[Background]
    ) -> Composition:
        project = partial(feature_for_worker, groups=named_groups(self, jobs))
        declared = self if self.declared is None else self.declared
        return replace(
            self,
            service=worker_service(self.service, service),
            bundles=tuple(project_bundle(bundle, project) for bundle in self.bundles),
            features=tuple(map(project, self.features)),
            websocket=None,
            mcp=None,
            webrtc=None,
            _derivation=replace(self._derivation, declared=declared, worker=True),
        )

    def override(self, *sources: OverrideSource) -> Composition:
        overrides = extend_overrides(self.overrides, sources)
        return replace(self, _derivation=replace(self._derivation, overrides=overrides))

    def for_test(
        self,
        *,
        bundles: Sequence[Bundle | str] = (),
        features: Sequence[Feature | str] = (),
        database: Database | Inherit | None = Inherit.DEFAULT,
        telemetry: Telemetry | Inherit | None = Inherit.DEFAULT,
        mcp: Mcp | Inherit | None = Inherit.DEFAULT,
        webrtc: WebRTC | Inherit | None = Inherit.DEFAULT,
        integrations: Sequence[Integration] | Inherit = Inherit.DEFAULT,
    ) -> Composition:
        if self.is_worker:
            reject_transports(mcp, webrtc)
        groups = select_bundles(self.bundles, bundles)
        selected = selected_feature_names(self.all_features, groups, features)
        if integrations is Inherit.DEFAULT:
            integrations = self.integrations
        settings = AppSettings(
            database=self.database if database is Inherit.DEFAULT else database,
            telemetry=self.telemetry if telemetry is Inherit.DEFAULT else telemetry,
            mcp=self.mcp if mcp is Inherit.DEFAULT else mcp,
            webrtc=self.webrtc if webrtc is Inherit.DEFAULT else webrtc,
            integrations=integrations,
        )
        services = app_services(settings)
        enabled = enabled_kinds(services.all_integrations)
        project = ProjectFeature(selected, enabled)
        declared = self if self.declared is None else self.declared
        return replace(
            self,
            bundles=tuple(project_bundle(bundle, project) for bundle in self.bundles),
            features=tuple(map(project, self.features)),
            database=services.database,
            telemetry=services.telemetry,
            mcp=services.mcp,
            webrtc=services.webrtc,
            integrations=services.integrations,
            _derivation=replace(self._derivation, declared=declared),
        )

    def container(self) -> AbstractAsyncContextManager[AsyncContainer]:
        return standalone_container(self)

    def check(self, app: FastAPI) -> CheckReport:
        return check_composition(app, self)
