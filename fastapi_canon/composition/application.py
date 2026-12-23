from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, fields, replace
from typing import Unpack

from dishka import AsyncContainer, Provider
from fastapi import APIRouter, FastAPI
from starlette.middleware import Middleware

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.errors import FeatureConfigurationError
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
    composition_service,
    error_options,
    requested_integrations,
    root_factory,
)
from .feature import (
    ErrorOptions,
    Feature,
    unique_instances,
    unique_provider_sources,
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
from .settings import (
    AppSettings,
    Inherit,
    app_services,
    enabled_kinds,
    expose_settings,
    isolated_settings,
)


class _CompositionOptions(AppSettings, total=False):
    prefix: str
    router_factory: Callable[[], APIRouter] | None


@dataclass(frozen=True, slots=True, init=False)
class Composition(CompositionConfig):
    @expose_settings(
        _CompositionOptions, default=None, defaults={"prefix": "", "integrations": ()}
    )
    def __init__(
        self,
        *,
        bundles: Sequence[Bundle] = (),
        features: Sequence[Feature] = (),
        errors: ErrorOptions | None = None,
        service: str | Service | None = None,
        logging: Logging | None = None,
        request_logging: bool = False,
        overrides: Sequence[Provider | Callable[[], Provider]] = (),
        middleware: Sequence[Middleware] = (),
        outer_middleware: Sequence[Middleware] = (),
        **options: Unpack[_CompositionOptions],
    ) -> None:
        prefix = options.pop("prefix", "")
        router_factory = options.pop("router_factory", None)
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
        services = app_services(options, requested=requested_integrations(all_features))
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
            unique_provider_sources(overrides, owner="Composition overrides"),
        )
        object.__setattr__(
            self, "middleware", unique_instances(middleware, Middleware, "middleware")
        )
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

    def override(self, *providers: Provider | Callable[[], Provider]) -> Composition:
        if not providers:
            raise FeatureConfigurationError("override expects at least one provider")
        overrides = unique_provider_sources(
            (*self.overrides, *providers), owner="Composition overrides"
        )
        copy = object.__new__(Composition)
        for name in Composition.__dataclass_fields__:
            object.__setattr__(copy, name, getattr(self, name))
        object.__setattr__(copy, "overrides", overrides)
        return copy

    @expose_settings(AppSettings, default=Inherit.DEFAULT)
    def for_test(
        self,
        *,
        bundles: Sequence[Bundle | str] = (),
        features: Sequence[Feature | str] = (),
        **settings: Unpack[AppSettings],
    ) -> Composition:
        raw_features: object = features
        if not isinstance(raw_features, Sequence) or isinstance(raw_features, str):
            raise FeatureConfigurationError(
                "for_test features must be a sequence of features or names"
            )
        groups = select_bundles(self.bundles, bundles)
        if not features and not groups:
            raise FeatureConfigurationError(
                "for_test expects at least one feature or bundle"
            )
        selected = selected_feature_names(self.all_features, groups, features)
        inherited: AppSettings = {
            "database": self.database,
            "telemetry": self.telemetry,
            "mcp": self.mcp,
            "webrtc": self.webrtc,
            "integrations": self.integrations,
        }
        services = app_services(isolated_settings(settings, inherited=inherited))
        enabled = enabled_kinds(services.all_integrations)
        projection = ProjectSelection(selected, enabled)
        return replace(
            self,
            bundles=tuple(map(projection.bundle, self.bundles)),
            features=tuple(map(projection.feature, self.features)),
            database=services.database,
            telemetry=services.telemetry,
            mcp=services.mcp,
            webrtc=services.webrtc,
            integrations=services.integrations,
        )

    def container(self) -> AbstractAsyncContextManager[AsyncContainer]:
        return standalone_container(self)

    def check(self, app: FastAPI) -> CheckReport:
        return check_composition(app, self)
