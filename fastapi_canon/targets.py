import asyncio
import inspect
import sys
import sysconfig
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager, suppress
from importlib import import_module
from pathlib import Path
from traceback import walk_tb
from typing import Any, NamedTuple

from fastapi import FastAPI
from pydantic import ValidationError

from .composition import Application, Worker
from .errors import ConfigurationError, MissingDependencyError

_PACKAGE = Path(__file__).resolve().parent
_STANDARD_LIBRARY = Path(sysconfig.get_path("stdlib"))
_INSTALLED = frozenset({"site-packages", "dist-packages"})


class Target(NamedTuple):
    value: Any
    created: bool


@contextmanager
def open_application(
    reference: str,
    *,
    root: Path,
    close_factory: Callable[[FastAPI], Coroutine[Any, Any, None]] | None = None,
) -> Iterator[FastAPI]:
    with application_path(root):
        target = resolve_target(reference, root=root)
        with application_from(
            target, reference, root=root, close_factory=close_factory
        ) as app:
            yield app


@contextmanager
def application_from(
    target: Target,
    reference: str,
    *,
    root: Path,
    close_factory: Callable[[FastAPI], Coroutine[Any, Any, None]] | None = None,
) -> Iterator[FastAPI]:
    value, created = target
    if isinstance(value, Application):
        value, created = _built(value, reference, root=root), True
    if isinstance(value, Worker):
        raise TypeError(
            f"{reference} is a Worker. Start it with: "
            f"fastapi-canon worker --app {reference}"
        )
    if not isinstance(value, FastAPI):
        raise TypeError(
            f"{reference} must resolve to an Application, a FastAPI application or "
            "a zero-argument factory returning one"
        )
    try:
        yield value
    finally:
        if created and close_factory is not None:
            try:
                asyncio.run(close_factory(value))
            except (Exception, SystemExit) as error:  # noqa: BLE001 -- user-defined teardown can raise arbitrary errors
                raise ConfigurationError(
                    f"Cannot close app from factory {reference!r} "
                    f"({type(error).__name__})"
                ) from None


def resolve_worker(reference: str, *, root: Path) -> Worker:
    value, _ = resolve_target(reference, root=root)
    if isinstance(value, Worker):
        return value
    kind = type(value).__name__
    raise TypeError(
        f"{reference} is not a Worker but {kind}. Serve an application with: "
        f"fastapi-canon serve --app {reference}"
    )


def resolve_target(reference: str, *, root: Path) -> Target:
    value = resolve_reference(reference, root=root)
    if isinstance(value, FastAPI) or not callable(value):
        return Target(value, created=False)
    return Target(_resolve_factory(value, reference, root=root), created=True)


def resolve_reference(reference: str, *, root: Path) -> Any:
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
        if isinstance(error, ModuleNotFoundError) and _contains(error.name, module):
            raise ConfigurationError(
                f"Cannot import {reference!r}: {_import_cause(error)}\n"
                "Check the module path and the configured project directory."
            ) from None
        raise _load_error(f"Cannot import {reference!r}", error, root=root) from None
    try:
        for part in attributes:
            value = getattr(value, part)
    except AttributeError:
        raise ConfigurationError(
            f"Cannot resolve attribute in {reference!r} (AttributeError); "
            "check each dotted attribute"
        ) from None
    except (Exception, SystemExit) as error:  # noqa: BLE001 -- attribute access runs application code
        raise _load_error(
            f"Cannot resolve attribute in {reference!r}", error, root=root
        ) from None
    return value


def relative_location(path: Path, line: int, root: Path) -> str:
    with suppress(ValueError):
        path = path.relative_to(root.resolve(), walk_up=True)
    return f"{path.as_posix()}:{line}"


def _built(application: Application, reference: str, *, root: Path) -> FastAPI:
    try:
        return application.build()
    except (Exception, SystemExit) as error:  # noqa: BLE001 -- providers and integrations run application code
        raise _load_error(f"Cannot build {reference!r}", error, root=root) from None


def _resolve_factory(value: Any, reference: str, *, root: Path) -> Any:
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
        raise _load_error(
            f"Cannot call factory {reference!r}", error, root=root
        ) from None
    if inspect.isawaitable(result) or inspect.isasyncgen(result):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError(f"{reference!r} must use a synchronous app factory")
    if inspect.isgenerator(result):
        result.close()
        raise TypeError(f"{reference!r} cannot return a generator from its factory")
    return result


def _contains(package: str | None, module: str) -> bool:
    return package is not None and f"{module}.".startswith(f"{package}.")


def _load_error(action: str, error: BaseException, *, root: Path) -> ConfigurationError:
    location = _application_location(error, root)
    place = f"\n  at {location}" if location else ""
    match error:
        case ConfigurationError() | MissingDependencyError() if _raised_by_canon(error):
            return ConfigurationError(f"{action}: {error}{place}")
        case ImportError() if cause := _import_cause(error):
            return ConfigurationError(f"{action}: {cause}{place}")
        case (
            ImportError() | SyntaxError() | TypeError() | AttributeError() | NameError()
        ):
            advice = ""
        case _:
            advice = (
                " Move runtime configuration into lifespan or runtime dependencies."
                " Pass settings to integrations and middleware with ref()."
            )
    return ConfigurationError(
        f"{action} ({type(error).__name__}){place}{_invalid_fields(error)}\n"
        f"The message is hidden because it can contain secrets.{advice}"
    )


def _invalid_fields(error: BaseException) -> str:
    if not isinstance(error, ValidationError):
        return ""
    issues = error.errors(include_url=False, include_context=False, include_input=False)
    fields = dict.fromkeys(
        f"{'.'.join(map(str, (error.title, *issue['loc'])))}: {issue['type']}"
        for issue in issues
    )
    return "".join(f"\n  {field}" for field in fields)


def _import_cause(error: ImportError) -> str | None:
    if error.name is None:
        return None
    if isinstance(error, ModuleNotFoundError):
        return f"No module named {error.name!r}"
    if error.name_from is None:
        return f"cannot import module {error.name!r}"
    circular = "partially initialized module" in str(error)
    hint = " (most likely due to a circular import)" if circular else ""
    return f"cannot import name {error.name_from!r} from {error.name!r}{hint}"


def _raised_by_canon(error: BaseException) -> bool:
    *_, (frame, _) = walk_tb(error.__traceback__)
    source = Path(frame.f_code.co_filename)
    path = source.resolve()
    return path.is_relative_to(_PACKAGE)


def _application_location(error: BaseException, root: Path) -> str | None:
    places = [
        (frame.f_code.co_filename, line) for frame, line in walk_tb(error.__traceback__)
    ]
    if isinstance(error, SyntaxError) and error.filename and error.lineno:
        places.append((error.filename, error.lineno))
    installed = None
    for filename, line in reversed(places):
        source = Path(filename)
        path = source.resolve()
        if filename.startswith("<") or path.is_relative_to(_PACKAGE):
            continue
        if not _INSTALLED.isdisjoint(path.parts):
            installed = installed or (path, line)
        elif not path.is_relative_to(_STANDARD_LIBRARY.resolve()):
            return relative_location(path, line, root)
    return relative_location(*installed, root) if installed else None


@contextmanager
def application_path(root: Path) -> Iterator[None]:
    previous = sys.path[:]
    sys.path.insert(0, str(root))
    try:
        yield
    finally:
        sys.path[:] = previous
