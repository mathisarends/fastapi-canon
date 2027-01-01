from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace

from dishka import AsyncContainer
from fastapi import APIRouter, FastAPI
from starlette.middleware import Middleware

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.integrations.base import Integration
from fastapi_canon.routing import Requirements

from .background import (
    DEFAULT_GRACE_SECONDS,
    Background,
    Option,
    declared_grace,
)
from .configuration import (
    CompositionConfig,
    Derivation,
    OverrideSource,
    application_gate,
    composition_service,
    declared_background,
    error_options,
    extend_overrides,
    root_factory,
)
from .feature import (
    ErrorOptions,
    Feature,
    declared_features,
    protected_features,
    shared_connection,
)
from .inputs import WebSocket
from .runtime import (
    UseCase,
    build_app,
    check_composition,
    new_app,
    run_use_case,
    standalone_container,
)
from .selection import ProjectFeature, selected_feature_names
from .settings import (
    declared_integrations,
    unique_instances,
)

_NOT_DERIVED = Derivation()


@dataclass(frozen=True, slots=True, init=False)
class Application(CompositionConfig):
    # smelt: ignore[complexity/excess-constructor-parameters] -- keep application options explicit
    def __init__(
        self,
        *,
        name: str | None = None,
        version: str | None = None,
        environment: str | None = None,
        features: Sequence[Feature] = (),
        errors: ErrorOptions | None = None,
        middleware: Sequence[Middleware] = (),
        prefix: str = "",
        router_factory: Callable[[], APIRouter] | None = None,
        websocket: WebSocket | None = None,
        integrations: Sequence[Integration] = (),
        background: Sequence[Background] = (),
        grace_seconds: Option[float] = DEFAULT_GRACE_SECONDS,
        requires: Requirements = (),
        _derivation: Derivation = _NOT_DERIVED,
    ) -> None:
        enabled = declared_integrations(integrations)
        object.__setattr__(self, "integrations", enabled)
        service = composition_service(
            enabled, name=name, version=version, environment=environment
        )
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "environment", environment)
        object.__setattr__(self, "service", service)
        gate = application_gate(requires)
        object.__setattr__(self, "requires", gate.requires)
        installed = protected_features(declared_features(features), gate)
        object.__setattr__(self, "features", installed)
        object.__setattr__(self, "websocket", websocket)
        shared = shared_connection(installed, websocket, gate.steps)
        object.__setattr__(self, "shared_websocket", shared)
        object.__setattr__(self, "errors", error_options(errors))
        object.__setattr__(
            self,
            "router_factory",
            root_factory(prefix=prefix, router_factory=router_factory),
        )
        object.__setattr__(self, "_derivation", _derivation)
        object.__setattr__(self, "background", declared_background(background))
        object.__setattr__(self, "grace_seconds", declared_grace(grace_seconds))
        object.__setattr__(
            self, "middleware", unique_instances(middleware, Middleware, "middleware")
        )

    def build(
        self,
        app: FastAPI | None = None,
        *,
        background: bool = True,
    ) -> FastAPI:
        target = new_app(self.service) if app is None else app
        return build_app(target, self, background=background)

    async def run[**Parameters, ResultT](
        self,
        use_case: type[UseCase[Parameters, ResultT]],
        /,
        *args: Parameters.args,
        **kwargs: Parameters.kwargs,
    ) -> ResultT:
        return await run_use_case(self, use_case, *args, **kwargs)

    def override(self, *sources: OverrideSource) -> Application:
        overrides = extend_overrides(self.overrides, sources)
        return replace(self, _derivation=replace(self._derivation, overrides=overrides))

    def for_test(
        self,
        *,
        features: Sequence[Feature | str] = (),
        integrations: Sequence[Integration] | None = None,
    ) -> Application:
        selected = selected_feature_names(self.features, features)
        active = (
            self.integrations
            if integrations is None
            else declared_integrations(integrations)
        )
        project = ProjectFeature(selected, frozenset(type(item) for item in active))
        declared = self if self.declared is None else self.declared
        return replace(
            self,
            features=tuple(map(project, self.features)),
            integrations=active,
            _derivation=replace(
                self._derivation, declared=declared, selected=frozenset(selected)
            ),
        )

    def container(self) -> AbstractAsyncContextManager[AsyncContainer]:
        return standalone_container(self)

    def check(self, app: FastAPI | None = None) -> CheckReport:
        return check_composition(new_app(self.service) if app is None else app, self)
