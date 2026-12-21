from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Hashable,
    Iterable,
)
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from inspect import isasyncgenfunction, iscoroutinefunction
from typing import Any, Concatenate, Literal

from dishka import DEFAULT_COMPONENT, AsyncContainer, DependencyKey, Scope
from fastapi import FastAPI

from fastapi_canon.composition.background_shutdown import BackgroundShutdown
from fastapi_canon.composition.job_logging import (
    LogFields,
    bind_job_fields,
    job_context,
)
from fastapi_canon.composition.lifespans import (
    ApplicationLifespan,
    callable_injection,
    read_signature,
)
from fastapi_canon.composition.scopes import background_dependency_available
from fastapi_canon.errors import FeatureConfigurationError

logger = logging.getLogger(__name__)

DEFAULT_GRACE_SECONDS = 5.0
_RESTART_DELAY_SECONDS = 1

type _Handler[**P] = Callable[P, Awaitable[None]]
type _Consumer[T, **P] = Callable[Concatenate[T, P], Awaitable[None]]
type _Source[T] = Callable[..., Awaitable[T | None] | AsyncIterator[T | None]]
type _Wakeup = Callable[..., asyncio.Event]


@dataclass(frozen=True, slots=True, kw_only=True)
class BackgroundOptions:
    grace_seconds: float = DEFAULT_GRACE_SECONDS

    def __post_init__(self) -> None:
        seconds = self.grace_seconds
        if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("grace_seconds must be finite and nonnegative")


class Background:
    def __init__(
        self,
        *,
        source: _Source[object] | None = None,
        poll_seconds: float = 1.0,
        concurrency: int = 1,
        wakeup: _Wakeup | None = None,
    ) -> None:
        self._jobs: list[_Job] = []
        self._handlers: dict[type[object], list[_Call]] = {}
        self._source = _Call(source, role="source") if source is not None else None
        self._poll_seconds = _delay(poll_seconds)
        self._concurrency = _concurrency(concurrency)
        self._wakeup = _signal(wakeup)
        if source is None and (
            poll_seconds != 1.0 or concurrency != 1 or wakeup is not None
        ):
            raise FeatureConfigurationError(
                "Background polling options require a source"
            )

    def on[T, **P](
        self,
        event_type: type[T],
        *,
        log_fields: LogFields[T] | None = None,
    ) -> Callable[[_Consumer[T, P]], _Consumer[T, P]]:
        if self._source is None:
            raise FeatureConfigurationError(
                "Background.on() requires Background(source=...)"
            )
        if (
            not isinstance(event_type, type)
            or event_type is type(None)
            or event_type is Any
        ):
            raise TypeError("Background.on() requires an event class")

        def register(handler: _Consumer[T, P]) -> _Consumer[T, P]:
            call = _Call(handler, positional=True, log_fields=log_fields)
            self._handlers.setdefault(event_type, []).append(call)
            return handler

        return register

    def task[**P](self) -> Callable[[_Handler[P]], _Handler[P]]:
        def register(handler: _Handler[P]) -> _Handler[P]:
            self._jobs.append(_Job(_Call(handler)))
            return handler

        return register

    def every[**P](
        self, *, seconds: float, wakeup: _Wakeup | None = None
    ) -> Callable[[_Handler[P]], _Handler[P]]:
        delay = _delay(seconds)
        signal = _signal(wakeup)

        def register(handler: _Handler[P]) -> _Handler[P]:
            self._jobs.append(_Job(_Call(handler), delay, signal))
            return handler

        return register

    def consume[T, **P](
        self,
        source: _Source[T],
        *,
        key: Callable[[T], Hashable] | None = None,
        concurrency: int = 1,
        poll_seconds: float = 1.0,
        wakeup: _Wakeup | None = None,
        log_fields: LogFields[T] | None = None,
    ) -> Callable[[_Consumer[T, P]], _Consumer[T, P]]:
        capacity = _concurrency(concurrency)
        if key is not None and _call_kind(key) != "sync":
            raise TypeError("key must be a synchronous callable")
        claim = _Call(source, positional=key is not None, role="source")
        delay = _delay(poll_seconds)
        signal = _signal(wakeup)

        def register(handler: _Consumer[T, P]) -> _Consumer[T, P]:
            call = _Call(handler, positional=True, log_fields=log_fields)
            self._jobs.append(_Job(call, delay, signal, claim, key, capacity))
            return handler

        return register

    async def run(
        self, container: AsyncContainer, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
    ) -> None:
        options = BackgroundOptions(grace_seconds=grace_seconds)
        plan = BackgroundPlan([self])
        plan.validate(container)
        await plan.run(container, options)

    def _plan(self) -> Iterable[_Job]:
        yield from self._jobs
        if self._source is None:
            return
        if not self._handlers:
            raise FeatureConfigurationError(
                "Background(source=...) requires at least one .on() handler"
            )
        yield _Job(
            _EventHandlers(self._source.name, self._handlers),
            self._poll_seconds,
            self._wakeup,
            self._source,
            concurrency=self._concurrency,
        )


class BackgroundPlan:
    def __init__(self, groups: Iterable[Background]) -> None:
        self._jobs = tuple(job for group in groups for job in group._plan())

    def validate(self, container: AsyncContainer | None) -> None:
        if container is not None and container.scope is not Scope.APP:
            raise FeatureConfigurationError(
                "Background handlers require an APP container"
            )
        for job in self._jobs:
            job.validate(container)

    def lifespan(
        self, container: AsyncContainer | None, options: BackgroundOptions
    ) -> ApplicationLifespan:
        @asynccontextmanager
        async def running(app: FastAPI) -> AsyncGenerator[None]:
            async with self._running(container, options, embedded=True):
                yield

        return running

    async def run(self, container: AsyncContainer, options: BackgroundOptions) -> None:
        async with self._running(container, options, embedded=False) as tasks:
            if tasks:
                await asyncio.wait(tasks)

    @asynccontextmanager
    async def _running(
        self,
        container: AsyncContainer | None,
        options: BackgroundOptions,
        *,
        embedded: bool,
    ) -> AsyncGenerator[list[asyncio.Task[None]]]:
        shutdown = BackgroundShutdown(options.grace_seconds)
        tasks = []
        async with asyncio.TaskGroup() as group:
            for job in self._jobs:
                run = job.run_restarting if embedded else job.run
                tasks.append(group.create_task(run(container, shutdown), name=job.name))
            try:
                yield tasks
            finally:
                await shutdown.stop()
                if tasks:
                    await asyncio.wait(tasks)


class _EventHandlers:
    def __init__(self, source: str, handlers: dict[type[object], list[_Call]]) -> None:
        self.name = source
        self._handlers = {event: tuple(calls) for event, calls in handlers.items()}

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        for calls in self._handlers.values():
            for call in calls:
                call.validate(container, scope)

    def bind_log_fields(self, item: object) -> None:
        for call in self._handlers.get(type(item), ()):
            call.bind_log_fields(item)

    async def invoke(self, container: AsyncContainer | None, *args: object) -> None:
        (event,) = args
        calls = self._handlers.get(type(event))
        if calls is None:
            raise FeatureConfigurationError(
                f"No background handler for {type(event).__qualname__} from {self.name}"
            )
        for call in calls:
            await call.invoke(container, event)


@dataclass(frozen=True, slots=True)
class _Job:
    handler: _Call | _EventHandlers
    delay_seconds: float | None = None
    wakeup: _Call | None = None
    source: _Call | None = None
    key: Callable[[Any], Hashable] | None = None
    concurrency: int = 1

    @property
    def name(self) -> str:
        return self.handler.name

    def validate(self, container: AsyncContainer | None) -> None:
        scope = Scope.APP if self.delay_seconds is None else Scope.REQUEST
        self.handler.validate(container, scope)
        if self.source is not None:
            self.source.validate(container, Scope.APP)
        if self.wakeup is not None:
            self.wakeup.validate(container, Scope.APP)

    async def run_restarting(
        self, container: AsyncContainer | None, shutdown: BackgroundShutdown
    ) -> None:
        while not shutdown.stopping:
            with job_context(self.name):
                try:
                    await self._start(container, shutdown)
                except Exception:
                    with shutdown.task():
                        logger.exception(
                            "Background task %s failed and restarts", self.name
                        )
                        await asyncio.sleep(_RESTART_DELAY_SECONDS)
                else:
                    return

    async def run(
        self, container: AsyncContainer | None, shutdown: BackgroundShutdown
    ) -> None:
        with job_context(self.name):
            await self._start(container, shutdown)

    def bind_log_fields(self, item: object) -> None:
        self.handler.bind_log_fields(item)

    async def invoke_scoped(
        self, container: AsyncContainer | None, *args: object
    ) -> None:
        if container is None:
            await self.handler.invoke(None, *args)
        else:
            async with container(scope=Scope.REQUEST) as scoped:
                await self.handler.invoke(scoped, *args)

    async def _start(
        self, container: AsyncContainer | None, shutdown: BackgroundShutdown
    ) -> None:
        with shutdown.task():
            if self.delay_seconds is None:
                await self.handler.invoke(container)
                return
            signal = asyncio.Event()
            if self.wakeup is not None:
                signal = await self.wakeup.invoke(container)
                if not isinstance(signal, asyncio.Event):
                    raise TypeError("Background wakeup must return an asyncio.Event")
            if self.source is None:
                await self._repeat(container, signal, shutdown=shutdown)
                return
        consumer = _Pump(self, container, signal, shutdown=shutdown)
        async with asyncio.TaskGroup() as group:
            for _ in range(self.concurrency):
                group.create_task(consumer.run(self.source, self.delay_seconds))

    async def _repeat(
        self,
        container: AsyncContainer | None,
        signal: asyncio.Event,
        *,
        shutdown: BackgroundShutdown,
    ) -> None:
        assert self.delay_seconds is not None
        while not shutdown.stopping:
            signal.clear()
            with job_context(self.name):
                try:
                    with shutdown.operation():
                        await self.invoke_scoped(container)
                except Exception:
                    logger.exception("Periodic task %s failed", self.name)
            if not shutdown.stopping:
                await _wait(signal, self.delay_seconds)


class _Pump:
    def __init__(
        self,
        job: _Job,
        container: AsyncContainer | None,
        signal: asyncio.Event,
        *,
        shutdown: BackgroundShutdown,
    ) -> None:
        self._job = job
        self._shutdown = shutdown
        self._container = container
        self._signal = signal
        self._lock = asyncio.Lock()
        self._busy: set[Hashable] = set()
        self._idle = False

    async def run(self, source: _Call, delay_seconds: float) -> None:
        with self._shutdown.task():
            while not self._shutdown.stopping:
                with job_context(self._job.name):
                    try:
                        await self._deliver(source, delay_seconds)
                    except Exception:
                        logger.exception("Consumer %s failed", self._job.name)
                await asyncio.sleep(0)

    async def _deliver(self, source: _Call, delay_seconds: float) -> None:
        async with AsyncExitStack() as release, AsyncExitStack() as stack:
            async with self._lock:
                if self._idle:
                    await _wait(self._signal, delay_seconds)
                self._signal.clear()
                self._idle = True
                claim = self._claim(source)
                item = await stack.enter_async_context(claim)
                if item is None:
                    return
                release.enter_context(self._shutdown.operation())
                self._job.bind_log_fields(item)
                if self._job.key is not None:
                    key = self._job.key(item)
                    if key in self._busy:
                        raise ValueError(
                            f"{source.name} returned a key already in flight"
                        )
                    self._busy.add(key)
                    release.callback(self._busy.remove, key)
                release.callback(self._signal.set)
                self._idle = False
            await self._job.invoke_scoped(self._container, item)

    @asynccontextmanager
    async def _claim(self, source: _Call) -> AsyncGenerator[Any]:
        args = () if self._job.key is None else (frozenset(self._busy),)
        result = await source.invoke(self._container, *args)
        if source.managed:
            async with result as item:
                yield item
        else:
            yield result


class _Call:
    def __init__(
        self,
        target: Callable[..., Any],
        *,
        positional: bool = False,
        role: Literal["source", "handler", "wakeup"] = "handler",
        log_fields: LogFields[Any] | None = None,
    ) -> None:
        if log_fields is not None and _call_kind(log_fields) != "sync":
            raise TypeError("log_fields must be a synchronous callable")
        self._log_fields = log_fields
        self.name = getattr(target, "__qualname__", type(target).__qualname__)
        self._label = f"Background {role} {self.name}"
        kind = _call_kind(target)
        self.managed = kind == "generator"
        self._sync = kind == "sync"
        self._validate_role(role)
        self._target: Callable[..., Any] = (
            asynccontextmanager(target) if self.managed else target
        )
        injection = callable_injection(target, owner=self._label)
        self._dependencies = injection.dependencies
        try:
            read_signature(target).bind(
                *([None] if positional else []), **dict(self._dependencies)
            )
        except TypeError as error:
            msg = f"{self._label} expects Inject[...] dependencies: {error}"
            raise FeatureConfigurationError(msg) from error

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        for _, dependency in self._dependencies:
            key = DependencyKey(dependency, DEFAULT_COMPONENT)
            if not background_dependency_available(container, key, scope):
                msg = (
                    f"{self._label} cannot resolve {dependency!r} in {scope.name} scope. "
                    "Check the provider and its dependencies. Background handlers have no request context."
                )
                raise FeatureConfigurationError(msg)

    def bind_log_fields(self, item: object) -> None:
        if self._log_fields is not None:
            bind_job_fields(item, self._log_fields, handler=self.name)

    async def invoke(self, container: AsyncContainer | None, *args: object) -> Any:
        services = {}
        if container is not None:
            services = {
                name: await container.get(dependency)
                for name, dependency in self._dependencies
            }
        result = self._target(*args, **services)
        if self.managed or self._sync:
            return result
        return await result

    def _validate_role(self, role: str) -> None:
        if self.managed and role != "source":
            raise FeatureConfigurationError("Only a background source may yield items")
        if self._sync != (role == "wakeup"):
            expected = "synchronous" if role == "wakeup" else "asynchronous"
            raise FeatureConfigurationError(f"{self._label} must be {expected}")


def _call_kind(target: Callable[..., Any]) -> Literal["sync", "async", "generator"]:
    if not callable(target):
        raise FeatureConfigurationError("Expected a callable")
    call = type(target).__call__
    if isasyncgenfunction(target) or isasyncgenfunction(call):
        return "generator"
    if iscoroutinefunction(target) or iscoroutinefunction(call):
        return "async"
    return "sync"


def _concurrency(value: int) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("concurrency must be a positive integer")
    return value


def _delay(seconds: float) -> float:
    if isinstance(seconds, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Background delay must be finite and positive")
    return seconds


def _signal(wakeup: _Wakeup | None) -> _Call | None:
    return _Call(wakeup, role="wakeup") if wakeup is not None else None


async def _wait(signal: asyncio.Event, seconds: float) -> None:
    if signal.is_set():
        await asyncio.sleep(0)
        return
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await signal.wait()
