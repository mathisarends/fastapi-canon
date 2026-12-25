import asyncio
import importlib
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any


def auth_session(
    module: ModuleType, credentials: Callable[[object], Awaitable[Mapping[str, str]]]
) -> Any:
    auth = importlib.import_module("..auth", module.__name__)
    return auth.AuthSession(auth.ClientAuth(get_credentials=credentials))


@asynccontextmanager
async def cancelled_on_exit[T](
    task: asyncio.Future[T],
) -> AsyncIterator[asyncio.Future[T]]:
    try:
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def all_cancelled_on_exit[T](
    tasks: list[asyncio.Task[T]],
) -> AsyncIterator[list[asyncio.Task[T]]]:
    try:
        yield tasks
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def released_on_exit(event: asyncio.Event) -> AsyncIterator[asyncio.Event]:
    try:
        yield event
    finally:
        event.set()


@contextmanager
def forgotten_modules(package: str) -> Iterator[None]:
    try:
        yield
    finally:
        for name in [
            name
            for name in sys.modules
            if name == package or name.startswith(f"{package}.")
        ]:
            del sys.modules[name]


@contextmanager
def imported_package(root: Path, package: str) -> Iterator[ModuleType]:
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    try:
        with forgotten_modules(package):
            yield importlib.import_module(f"{package}.websocket")
    finally:
        sys.path.remove(str(root))
