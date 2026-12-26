import asyncio
import inspect
import sys
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from .errors import ConfigurationError


@contextmanager
def open_application(
    reference: str,
    *,
    root: Path,
    close_factory: Callable[[FastAPI], Coroutine[Any, Any, None]] | None = None,
) -> Iterator[FastAPI]:
    with application_path(root):
        value = resolve_reference(reference)
        with application_from(value, reference, close_factory=close_factory) as app:
            yield app


@contextmanager
def application_from(
    value: Any,
    reference: str,
    *,
    close_factory: Callable[[FastAPI], Coroutine[Any, Any, None]] | None = None,
) -> Iterator[FastAPI]:
    factory = callable(value) and not isinstance(value, FastAPI)
    if factory:
        value = _resolve_factory(value, reference)
    if not isinstance(value, FastAPI):
        raise TypeError(
            f"{reference} must resolve to a FastAPI application or a "
            "zero-argument factory returning one"
        )
    try:
        yield value
    finally:
        if factory and close_factory is not None:
            try:
                asyncio.run(close_factory(value))
            except (Exception, SystemExit) as error:  # noqa: BLE001 -- user-defined teardown can raise arbitrary errors
                raise ConfigurationError(
                    f"Cannot close app from factory {reference!r} "
                    f"({type(error).__name__})"
                ) from None


def load_reference(reference: str, *, root: Path) -> Any:
    with application_path(root):
        return resolve_reference(reference)


def resolve_reference(reference: str) -> Any:
    module, separator, attribute = reference.partition(":")
    attributes = attribute.split(".")
    is_path = "/" in module or "\\" in module
    importable = not is_path and all(module.split("."))
    if (
        not separator
        or not importable
        or not all(part.isidentifier() for part in attributes)
    ):
        raise ConfigurationError(
            f"Invalid target {reference!r}; use an explicit module:attribute "
            "target with optional dotted attributes"
        )
    try:
        value: Any = import_module(module)
    except (Exception, SystemExit) as error:  # noqa: BLE001 -- application imports may fail arbitrarily
        hint = _import_hint(module, error)
        raise ConfigurationError(
            f"Cannot import {reference!r} ({type(error).__name__}). {hint}"
        ) from None
    try:
        for part in attributes:
            value = getattr(value, part)
    except (Exception, SystemExit) as error:  # noqa: BLE001 -- attribute access runs application code
        raise ConfigurationError(
            f"Cannot resolve attribute in {reference!r} ({type(error).__name__}); "
            "check each dotted attribute"
        ) from None
    return value


def _import_hint(module: str, error: BaseException) -> str:
    missing = error.name if isinstance(error, ModuleNotFoundError) else None
    if missing and (module == missing or module.startswith(missing + ".")):
        return "Check the module path and the configured project directory."
    if isinstance(error, SyntaxError) and error.filename:
        location = f"{Path(error.filename).name}:{error.lineno}"
    else:
        frame = error.__traceback__
        while frame and frame.tb_next:
            frame = frame.tb_next
        if not frame:
            return "Check the code that runs during import."
        location = f"{Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}"
    match error:
        case ModuleNotFoundError():
            return f"Check the dependencies imported at {location}."
        case TypeError():
            return f"Check the call or expression at {location} during import."
        case _:
            return (
                f"Check the code at {location}. Move runtime configuration into "
                "lifespan or runtime dependencies."
            )


def _resolve_factory(value: Any, reference: str) -> Any:
    call = inspect.getattr_static(type(value), "__call__", None)
    if inspect.iscoroutinefunction(value) or inspect.iscoroutinefunction(call):
        raise TypeError(f"{reference!r} must use a synchronous app factory")
    if any(
        inspect.isgeneratorfunction(item) or inspect.isasyncgenfunction(item)
        for item in (value, call)
    ):
        raise TypeError(f"{reference!r} cannot use a generator factory")
    try:
        inspect.signature(value).bind()
    except (Exception, SystemExit):  # noqa: BLE001 -- signature inspection runs application code
        raise TypeError(
            f"{reference!r} must be an inspectable zero-argument factory"
        ) from None
    try:
        result = value()
    except (Exception, SystemExit) as error:  # noqa: BLE001 -- application factories may fail arbitrarily
        raise ConfigurationError(
            f"Cannot call factory {reference!r} ({type(error).__name__}); move "
            "runtime configuration into lifespan or runtime dependencies"
        ) from None
    if inspect.isawaitable(result) or inspect.isasyncgen(result):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError(f"{reference!r} must use a synchronous app factory")
    if inspect.isgenerator(result):
        result.close()
        raise TypeError(f"{reference!r} cannot return a generator from its factory")
    return result


@contextmanager
def application_path(root: Path) -> Iterator[None]:
    previous = sys.path[:]
    sys.path.insert(0, str(root))
    try:
        yield
    finally:
        sys.path[:] = previous
