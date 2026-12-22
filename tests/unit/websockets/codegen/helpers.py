import asyncio
import importlib
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import ModuleType
from typing import Protocol


class Closable(Protocol):
    async def close(self) -> None: ...


@asynccontextmanager
async def closed_on_exit[T: Closable](resource: T) -> AsyncIterator[T]:
    try:
        yield resource
    finally:
        await resource.close()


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
            yield importlib.import_module(package)
    finally:
        sys.path.remove(str(root))
