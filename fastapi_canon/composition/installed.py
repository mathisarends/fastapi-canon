from fastapi import FastAPI

from fastapi_canon.diagnostics import CheckReport
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import CheckLog

from .bindings import (
    ENDPOINT_DEPENDENCIES,
    Availability,
    check_installed_dependencies,
    uses_external_container,
)
from .installation import Installation
from .integration_routes import check_later_routes, check_native_sockets
from .routes import check_installed
from .settings import configured_logging


def check_installation(app: FastAPI, installed: Installation) -> CheckReport:
    description = installed.description
    if description is None:
        raise FeatureConfigurationError("Application description is unavailable")
    dependencies = check_installed_dependencies(
        app,
        description,
        container=installed.container,
        gate_types=installed.gate_types,
    )
    later = check_later_routes(app, installed)
    native = CheckLog([], [])
    check_native_sockets(
        (app.router,),
        description,
        external=uses_external_container(app, installed.container),
        available=Availability(installed.container, installed.gate_types),
        log=native,
    )
    logging = None if installed.worker else configured_logging(installed.integrations)
    exclusions = () if logging is None else logging.requests.exclude_success
    current = check_installed(
        app,
        description,
        exclude_success=tuple(item for item in exclusions if isinstance(item, str)),
    )
    built = installed.report or CheckReport((), ())
    checks = (*later.checks, *native.results, *dependencies.checks, *current.checks)
    repeated = {check.name for check in checks}
    kept = tuple(
        check
        for check in built.checks
        if check.name not in repeated
        and check.name.partition(":")[0] != ENDPOINT_DEPENDENCIES
    )
    return CheckReport(
        tuple(
            dict.fromkeys(
                (
                    *built.issues,
                    *later.issues,
                    *native.issues,
                    *dependencies.issues,
                    *current.issues,
                )
            )
        ),
        (*kept, *checks),
    )
