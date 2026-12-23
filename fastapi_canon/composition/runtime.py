from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Protocol

from dishka import AsyncContainer
from fastapi import FastAPI

from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
)
from fastapi_canon.errors import FeatureConfigurationError

from .assembly import apply_composition
from .background import BackgroundOptions
from .bindings import ENDPOINT_DEPENDENCIES, check_installed_dependencies
from .checks import (
    prepare_composition,
    prepare_standalone_container,
    raise_check_errors,
)
from .configuration import CompositionConfig, background_plan, logging_context
from .installation import (
    INSTALLATION_STATE_KEY,
    Installation,
    installed_description,
    pending_finalizers,
    validate_applied_composition,
)
from .routes import check_installed
from .scopes import Scoped


class UseCase[**Parameters, ResultT](Protocol):
    """A service that Composition.run can resolve and call once."""

    async def __call__(
        self, /, *args: Parameters.args, **kwargs: Parameters.kwargs
    ) -> ResultT:
        """Return the result for the arguments supplied by the caller."""


def build_app(
    app: FastAPI,
    composition: CompositionConfig,
    background: bool | BackgroundOptions,
) -> FastAPI:
    options = _background_options(background)
    finalizers = pending_finalizers(app, composition)
    try:
        if not apply_composition(app, composition, finalizers, background=options):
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
        execute = Scoped(container, use_case)
        return await execute(*args, **kwargs)


async def run_background_jobs(
    composition: CompositionConfig, grace_seconds: float
) -> None:
    options = BackgroundOptions(grace_seconds=grace_seconds)
    async with standalone_container(composition) as container:
        plan = background_plan(composition)
        await plan.run(container, options)


@asynccontextmanager
async def standalone_container(
    composition: CompositionConfig,
) -> AsyncGenerator[AsyncContainer, None]:
    with logging_context(composition.logging, composition.service):
        container = prepare_standalone_container(composition)
        try:
            yield container
        finally:
            await container.close()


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
            (CheckResult("installation", "failed"),),
        )
    return check_app(app)


def check_app(app: FastAPI) -> CheckReport:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    installed = getattr(app.state, INSTALLATION_STATE_KEY, None)
    if not isinstance(installed, Installation):
        raise FeatureConfigurationError(
            "Build a Composition into the app before checking it"
        )
    description = installed.description
    if description is None:
        raise FeatureConfigurationError("Composition description is unavailable")
    dependencies = check_installed_dependencies(
        app,
        description,
        container=installed.container,
        gate_types=installed.gate_types,
    )
    logging = installed.logging
    current = check_installed(
        app,
        description,
        installed.features,
        exclude_success=() if logging is None else logging.requests.exclude_success,
    )
    built = installed.report or CheckReport((), ())
    repeated = {check.name for check in (*dependencies.checks, *current.checks)}
    kept = tuple(
        check
        for check in built.checks
        if check.name not in repeated
        and check.name.partition(":")[0] != ENDPOINT_DEPENDENCIES
    )
    return CheckReport(
        tuple(dict.fromkeys((*built.issues, *dependencies.issues, *current.issues))),
        (*kept, *dependencies.checks, *current.checks),
    )


def inspect_app(app: FastAPI) -> CompositionInfo:
    raw_app: object = app
    if not isinstance(raw_app, FastAPI):
        raise FeatureConfigurationError("app must be a FastAPI instance")
    return installed_description(app)


def _background_options(value: object) -> BackgroundOptions | None:
    match value:
        case BackgroundOptions():
            return value
        case bool():
            return BackgroundOptions() if value else None
        case _:
            raise FeatureConfigurationError(
                "background must be a bool or BackgroundOptions"
            )
