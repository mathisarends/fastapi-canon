from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial

from dishka import (
    AsyncContainer,
    Provider,
)
from fastapi import APIRouter, FastAPI
from starlette.middleware import Middleware

from fastapi_canon.composition.background import (
    DEFAULT_GRACE_SECONDS,
    BackgroundOptions,
)
from fastapi_canon.composition.checks import (
    check_installed,
    prepare_composition,
    prepare_standalone_container,
    raise_check_errors,
)
from fastapi_canon.composition.configuration import CompositionConfig, background_plan
from fastapi_canon.composition.feature import (
    ErrorOptions,
    Feature,
    unique_instances,
    unique_provider_sources,
    validate_bool,
    validate_unique_feature_names,
)
from fastapi_canon.composition.installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    apply_composition,
    installed_description,
    pending_finalizers,
    validate_applied_composition,
)
from fastapi_canon.composition.logging_runtime import configured_logging
from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration
from fastapi_canon.logging import Logging
from fastapi_canon.openapi import (
    validate_openapi_contracts,
)
from fastapi_canon.routing.api_router import APIRouter as CanonAPIRouter


@dataclass(frozen=True, slots=True, init=False)
class Composition(CompositionConfig):
    def __init__(
        self,
        *,
        features: Sequence[Feature] = (),
        errors: ErrorOptions | None = None,
        prefix: str = "",
        router_factory: Callable[[], APIRouter] | None = None,
        integrations: Sequence[Integration] = (),
        logging: Logging | None = None,
        request_logging: bool = False,
        overrides: Sequence[Provider | Callable[[], Provider]] = (),
        middleware: Sequence[Middleware] = (),
        outer_middleware: Sequence[Middleware] = (),
    ) -> None:
        if logging is not None and not isinstance(logging, Logging):
            raise FeatureConfigurationError("logging must be Logging or None")
        object.__setattr__(self, "logging", logging)
        validate_bool(request_logging, "request_logging")
        object.__setattr__(self, "request_logging", request_logging)
        normalized_features = unique_instances(features, Feature, "features")
        validate_unique_feature_names(normalized_features)
        object.__setattr__(
            self,
            "integrations",
            _normalize_integrations(integrations, normalized_features),
        )
        raw_errors: object = errors
        if raw_errors is not None and not isinstance(raw_errors, ErrorOptions):
            msg = "errors must be an ErrorOptions instance or None"
            raise FeatureConfigurationError(msg)
        object.__setattr__(self, "features", normalized_features)
        object.__setattr__(
            self, "errors", errors if errors is not None else ErrorOptions()
        )
        object.__setattr__(
            self, "router_factory", _root_factory(prefix, router_factory)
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
        options = _background_options(background)
        finalizers = pending_finalizers(app, self)
        try:
            if not apply_composition(app, self, finalizers, background=options):
                raise_check_errors(self.check(app))
            app.openapi_schema = None
            validate_openapi_contracts(app)
        except BaseException:
            finalizers()
            raise
        return app

    async def run_background(
        self, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
    ) -> None:
        options = BackgroundOptions(grace_seconds=grace_seconds)
        async with self.container() as container:
            plan = background_plan(self)
            await plan.run(container, options)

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

    def for_test(
        self,
        *,
        features: Sequence[str],
        integrations: Sequence[Integration] | None = None,
    ) -> Composition:
        raw_features: object = features
        if not isinstance(raw_features, Sequence) or isinstance(raw_features, str):
            raise FeatureConfigurationError("for_test features must be a list of names")
        if not features:
            raise FeatureConfigurationError("for_test expects at least one feature")
        known = {feature.name for feature in self.features}
        selected: set[str] = set()
        for index, name in enumerate(features):
            if name not in known:
                available = ", ".join(repr(feature.name) for feature in self.features)
                msg = (
                    f"for_test features[{index}] names unknown feature {name!r}; "
                    f"available: {available or 'none'}"
                )
                raise FeatureConfigurationError(msg)
            if name in selected:
                msg = f"for_test features[{index}] repeats feature {name!r}"
                raise FeatureConfigurationError(msg)
            selected.add(name)
        active = self.integrations if integrations is None else tuple(integrations)
        enabled = {type(integration) for integration in active}
        test_features = [
            _test_feature(feature, selected=feature.name in selected, enabled=enabled)
            for feature in self.features
        ]
        return Composition(
            features=test_features,
            errors=self.errors,
            router_factory=self.router_factory,
            integrations=active,
            logging=self.logging,
            request_logging=self.request_logging,
            overrides=self.overrides,
            middleware=self.middleware,
            outer_middleware=self.outer_middleware,
        )

    @asynccontextmanager
    async def container(self) -> AsyncGenerator[AsyncContainer, None]:
        with configured_logging(self.logging):
            container = prepare_standalone_container(self)
            try:
                yield container
            finally:
                await container.close()

    def check(self, app: FastAPI) -> CheckReport:
        if not isinstance(app, FastAPI):
            raise FeatureConfigurationError("app must be a FastAPI instance")
        installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
        if installed is not None:
            try:
                validate_applied_composition(app, self)
            except FeatureConfigurationError as error:
                return CheckReport(
                    (
                        CheckIssue(
                            "canon.composition.E001",
                            str(error),
                            "Use the composition installed on this application.",
                        ),
                    ),
                    (CheckResult("installation", "failed"),),
                )
            return check_app(app)
        return prepare_composition(app, self).report


def check_app(app: FastAPI) -> CheckReport:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation):
        raise FeatureConfigurationError(
            "Build a Composition into the app before checking it"
        )
    return check_installed(app, installed.description, installed.features)


def inspect_app(app: FastAPI) -> CompositionInfo:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    return installed_description(app)


def _background_options(value: object) -> BackgroundOptions | None:
    if isinstance(value, BackgroundOptions):
        return value
    if isinstance(value, bool):
        return BackgroundOptions() if value else None
    raise FeatureConfigurationError("background must be a bool or BackgroundOptions")


def _normalize_integrations(
    integrations: Sequence[Integration],
    features: Sequence[Feature],
) -> tuple[Integration, ...]:
    normalized_integrations = unique_instances(
        integrations, Integration, "integrations"
    )
    enabled: dict[type[Integration], int] = {}
    for index, integration in enumerate(normalized_integrations):
        previous = enabled.setdefault(type(integration), index)
        if previous != index:
            msg = (
                f"integrations[{index}] enables {type(integration).__name__} "
                f"again; integrations[{previous}] already configures it"
            )
            raise FeatureConfigurationError(msg)
    requested = dict.fromkeys(
        part.integration for feature in features for part in feature.integrations
    )
    defaults = (
        kind() for kind in requested if kind.auto_enable and kind not in enabled
    )
    return (*normalized_integrations, *defaults)


def _root_factory(
    prefix: str, router_factory: Callable[[], APIRouter] | None
) -> Callable[[], APIRouter] | None:
    raw_router_factory: object = router_factory
    if raw_router_factory is not None and not callable(raw_router_factory):
        msg = "router_factory must be callable or None"
        raise FeatureConfigurationError(msg)
    if (
        not isinstance(prefix, str)
        or (prefix and not prefix.startswith("/"))
        or prefix.endswith("/")
    ):
        raise FeatureConfigurationError(
            "prefix must be empty or start with '/' without a trailing '/'"
        )
    if prefix:
        if router_factory is not None:
            raise FeatureConfigurationError("Use either prefix or router_factory")
        return partial(CanonAPIRouter, prefix=prefix)
    return router_factory


def _test_feature(
    feature: Feature, *, selected: bool, enabled: set[type[Integration]]
) -> Feature:
    if selected:
        parts = tuple(
            part for part in feature.integrations if part.integration in enabled
        )
        if parts == feature.integrations:
            return feature
        return Feature(
            name=feature.name,
            routers=feature.routers,
            background=feature.background,
            providers=feature.providers,
            integrations=parts,
            errors=feature.errors,
            exception_handlers=feature.exception_handlers,
            lifespan=feature.lifespan,
            checks=feature.checks,
        )
    registry = feature.error_registry
    return Feature(
        name=feature.name,
        providers=feature.providers,
        errors=tuple(registry) if registry is not None else (),
        exception_handlers=feature.exception_handlers,
    )
