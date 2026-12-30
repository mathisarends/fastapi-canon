from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path

from fastapi import FastAPI

from fastapi_canon.composition.installation import close_installed_app
from fastapi_canon.configuration import (
    config_path,
    configured_app,
    configured_workers,
    read_configuration,
)
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import open_application


def installed_application(
    reference: str, *, root: Path
) -> AbstractContextManager[FastAPI]:
    return open_application(reference, root=root, close_factory=close_installed_app)


def application_target(
    app: str | None, paths: Sequence[Path] | None
) -> tuple[str, Path]:
    path = one_config(paths)
    if app is not None:
        return app, Path.cwd() if path is None else path.parent
    if path is None:
        path = config_path().resolve()
        if not path.is_file():
            raise ConfigurationError("Supply --app module:app or --config")
    target = configured_app(read_configuration(path))
    if not isinstance(target, str) or not target.strip():
        raise ConfigurationError(f"{path}: set app or pass --app module:app")
    return target, path.parent


def worker_target(app: str | None, paths: Sequence[Path] | None) -> tuple[str, Path]:
    path = one_config(paths)
    if app is not None:
        return app, Path.cwd() if path is None else path.parent
    if path is None:
        path = config_path().resolve()
        if not path.is_file():
            raise ConfigurationError("Supply --app module:worker or --config")
    workers = configured_workers(read_configuration(path), path=path)
    if len(workers) != 1:
        known = ", ".join(workers) or "none"
        raise ConfigurationError(f"Choose a worker with --app. {path} lists: {known}.")
    return workers[0], path.parent


def one_config(paths: Sequence[Path] | None) -> Path | None:
    if not paths:
        return None
    if len(paths) > 1:
        raise ConfigurationError("This command accepts a single --config")
    return paths[0].resolve()
