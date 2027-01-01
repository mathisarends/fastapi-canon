from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import AbstractContextManager, asynccontextmanager
from functools import partial
from inspect import getattr_static, iscoroutinefunction
from typing import TYPE_CHECKING, NamedTuple, Protocol

from dishka import AsyncContainer, make_async_container
from fastapi import FastAPI

from fastapi_canon.diagnostics import CheckIssue, CheckReport, CheckResult
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError

from .assembly import apply_composition
from .checks import (
    prepare_composition,
    prepare_standalone,
    raise_check_errors,
)
from .configuration import (
    CompositionConfig,
    background_run,
    early_logging,
    integrations_with_settings,
    logging_context,
)
from .installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    integration_finalizers,
    pending_finalizers,
    validate_applied_composition,
)
from .process import Process, Stage
from .reports import check_app
from .requirements import standalone_settings
from .scopes import Scoped
from .settings import configured_logging

if TYPE_CHECKING:
    from fastapi_canon.integrations.logging import UvicornConfig
    from fastapi_canon.service import Service


class StartupError(FeatureConfigurationError):
    pass


class UseCase[**Parameters, ResultT](Protocol):
    """A service that Application.run can resolve and call once."""

    async def __call__(
        self, /, *args: Parameters.args, **kwargs: Parameters.kwargs
    ) -> ResultT:
        """Return the result for the arguments supplied by the caller."""


def server_logging(app: FastAPI) -> UvicornConfig | None:
    installed = _installation(app)
    composition = installed.composition
    try:
        integrations = integrations_with_settings(composition, installed.container)
    except FeatureConfigurationError as error:
        raise StartupError(str(error)) from None
    logging = configured_logging(integrations)
    if logging is None or composition.service is None:
        return None
    from fastapi_canon.integrations.logging import uvicorn_config  # noqa: PLC0415 -- load logging parts only when used

    return uvicorn_config(logging, service=composition.service)


def new_app(service: Service | None, *, documented: bool = True) -> FastAPI:
    app = FastAPI() if documented else FastAPI(openapi_url=None)
    if service is not None:
        app.title = service.name
        app.version = service.version or app.version
    return app


def build_app(
    app: FastAPI,
    composition: CompositionConfig,
    *,
    background: bool = True,
) -> FastAPI:
    selected = background_run(composition, background=background)
    finalizers = pending_finalizers(app, composition)
    try:
        if not apply_composition(app, composition, finalizers, background=selected):
            raise_check_errors(check_composition(app, composition))
            app.openapi_schema = None
        app.openapi()
    except BaseException:
        finalizers()
        raise
    return app


async def run_use_case[**Parameters, ResultT](
    composition: CompositionConfig,
    use_case: type[UseCase[Parameters, ResultT]],
    /,
    *args: Parameters.args,
    **kwargs: Parameters.kwargs,
) -> ResultT:
    async with standalone_container(composition) as container:
        if not iscoroutinefunction(getattr_static(use_case, "__call__", None)):
            raise ConfigurationError("Application.run requires an async __call__")
        async with Scoped(container, use_case).open() as execute:
            return await execute(*args, **kwargs)


@asynccontextmanager
async def standalone_container(
    composition: CompositionConfig,
    stages: Callable[[AsyncContainer], Iterable[Stage]] = lambda _: (),
    logging: Callable[[AsyncContainer], AbstractContextManager[None]] | None = None,
) -> AsyncGenerator[AsyncContainer, None]:
    with early_logging(composition):
        finalizers = integration_finalizers(composition)
        try:
            prepared = prepare_standalone(composition)
            settings = standalone_settings(composition, prepared)
        except BaseException:
            finalizers()
            raise
        container = prepared.container or make_async_container()
        activate = (
            logging if logging is not None else partial(logging_context, composition)
        )
        process = Process(
            container, finalizers, settings, partial(activate, container)
        )
        async with process.open(stages(container)):
            yield container


def check_composition(app: FastAPI, composition: CompositionConfig) -> CheckReport:
    if not isinstance(app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if installed is None:
        return prepare_composition(app, composition).report
    try:
        validate_applied_composition(app, composition)
    except FeatureConfigurationError as error:
        return CheckReport(
            (
                CheckIssue(
                    "canon.composition.E001",
                    str(error),
                    "Use the composition installed on this application.",
                ),
            ),
            (CheckResult("composition.installation", "failed"),),
        )
    return check_app(app)


def _installation(app: FastAPI) -> _Installed:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation) or installed.composition is None:
        raise FeatureConfigurationError(
            "Build an Application into the app before running it"
        )
    return _Installed(installed.composition, installed.container)


class _Installed(NamedTuple):
    composition: CompositionConfig
    container: AsyncContainer | None
