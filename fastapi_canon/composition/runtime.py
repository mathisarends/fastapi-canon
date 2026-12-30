from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Iterable
from contextlib import AbstractContextManager, asynccontextmanager
from dataclasses import dataclass
from inspect import getattr_static, iscoroutinefunction
from typing import TYPE_CHECKING, Protocol

from dishka import AsyncContainer
from fastapi import FastAPI

from fastapi_canon.diagnostics import CheckIssue, CheckReport, CheckResult
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError

from .assembly import apply_composition
from .background import DEFAULT_GRACE_SECONDS
from .checks import (
    prepare_composition,
    prepare_standalone_container,
    raise_check_errors,
)
from .configuration import (
    CompositionConfig,
    as_worker,
    background_run,
    logging_context,
    named_worker,
)
from .installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    integration_finalizers,
    pending_finalizers,
    validate_applied_composition,
)
from .process import Process, Stage
from .reports import check_app, with_workers
from .scopes import Scoped

if TYPE_CHECKING:
    from fastapi_canon.logging import UvicornConfig


class UseCase[**Parameters, ResultT](Protocol):
    """A service that Application.run can resolve and call once."""

    async def __call__(
        self, /, *args: Parameters.args, **kwargs: Parameters.kwargs
    ) -> ResultT:
        """Return the result for the arguments supplied by the caller."""


@dataclass(frozen=True, slots=True)
class WorkerApp:
    app: FastAPI
    serves_routes: bool


def worker_app(app: FastAPI, name: str) -> WorkerApp:
    composition = _installed_composition(app)
    worker = named_worker(composition, name)
    return WorkerApp(build_worker(composition, name), bool(worker.routers))


def server_logging(app: FastAPI) -> UvicornConfig | None:
    composition = _installed_composition(app)
    if composition.logging is None or composition.service is None:
        return None
    from fastapi_canon.logging import uvicorn_config  # noqa: PLC0415 -- load logging parts only when used

    return uvicorn_config(composition.logging, service=composition.service)


def process_logging(app: FastAPI) -> AbstractContextManager[None]:
    composition = _installed_composition(app)
    return logging_context(composition.logging, composition.service)


def build_worker(composition: CompositionConfig, name: str) -> FastAPI:
    worker = named_worker(composition, name)
    return build_app(worker.application(), as_worker(composition, worker))


def build_app(
    app: FastAPI,
    composition: CompositionConfig,
    *,
    background: bool = True,
    grace_seconds: float = DEFAULT_GRACE_SECONDS,
) -> FastAPI:
    selected = background_run(
        composition, background=background, grace_seconds=grace_seconds
    )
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
) -> AsyncGenerator[AsyncContainer, None]:
    with logging_context(composition.logging, composition.service):
        finalizers = integration_finalizers(composition)
        try:
            container = prepare_standalone_container(composition)
        except BaseException:
            finalizers()
            raise
        async with Process(container, finalizers).open(stages(container)):
            yield container


def check_composition(app: FastAPI, composition: CompositionConfig) -> CheckReport:
    if not isinstance(app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if installed is None:
        report = prepare_composition(app, composition).report
        return with_workers(report, composition)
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


def _installed_composition(app: FastAPI) -> CompositionConfig:
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation) or installed.composition is None:
        raise FeatureConfigurationError(
            "Build an Application into the app before running it"
        )
    return installed.composition
