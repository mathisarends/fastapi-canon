from __future__ import annotations

import asyncio
import logging
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Hashable,
    Iterable,
    Sequence,
)
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from typing import Any, Concatenate, overload

from dishka import AsyncContainer, Scope
from fastapi import APIRouter, FastAPI

from fastapi_canon.composition.lifespans import ApplicationLifespan
from fastapi_canon.composition.settings import (
    sequence_items,
    single_line_name,
    unique_instances,
)
from fastapi_canon.errors import (
    ConfigurationError,
    FeatureConfigurationError,
)
from fastapi_canon.integration import JobTracing
from fastapi_canon.logging import jobs
from fastapi_canon.routing import keyword_decorator

from .invocation import (
    Invocation,
    Option,
    Setting,
    SharedEvent,
    Wakeup,
    bind_option,
    call_kind,
    declared_option,
    nonnegative_grace,
    optional_invocation,
    positive_concurrency,
    positive_delay,
    resolved_option,
    settings_fields,
    wakeup_invocation,
)
from .leadership import DeclaredLeadership, Leadership
from .lease import ClaimLease, DeclaredLease, Lease, claim_deadline
from .shutdown import BackgroundShutdown, Shutdown
from .worker_exit import WorkerExit

logger = logging.getLogger(__name__)

DEFAULT_GRACE_SECONDS = 5.0
_RESTART_DELAY_SECONDS = 1

type _Handler[**P] = Callable[P, Awaitable[None]]
type _Consumer[T, **P] = Callable[Concatenate[T, P], Awaitable[None]]
type _Source[T] = Callable[..., Awaitable[T | None] | AsyncIterator[T | None]]


class Background[SettingsT]:
    @overload
    def __init__(
        self: Background[object],
        *,
        settings: None = None,
        source: _Source[object] | None = None,
        poll_seconds: Option[float] = 1.0,
        concurrency: Option[int] = 1,
        wakeup: Wakeup | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        *,
        settings: type[SettingsT],
        source: _Source[object] | None = None,
        poll_seconds: Option[float] = 1.0,
        concurrency: Option[int] = 1,
        wakeup: Wakeup | None = None,
    ) -> None: ...

    def __init__(
        self,
        *,
        settings: type[SettingsT] | None = None,
        source: _Source[object] | None = None,
        poll_seconds: Option[float] = 1.0,
        concurrency: Option[int] = 1,
        wakeup: Wakeup | None = None,
    ) -> None:
        self._settings = settings
        self._jobs: list[_Declaration] = []
        self._handlers: dict[type[object], list[Invocation]] = {}
        self._source = optional_invocation(source, role="source")
        self._poll_seconds = declared_option(poll_seconds, positive_delay)
        self._concurrency = declared_option(concurrency, positive_concurrency)
        self._wakeup = wakeup_invocation(wakeup)
        _validate_polling(
            self._source,
            poll_seconds=poll_seconds,
            concurrency=concurrency,
            wakeup=wakeup,
        )

    def __repr__(self) -> str:
        calls = [*(job.handler.name for job in self._jobs)]
        for handlers in self._handlers.values():
            calls.extend(handler.name for handler in handlers)
        return f"Background({', '.join(dict.fromkeys(calls)) or 'no handlers'})"

    @property
    def settings(self) -> SettingsT:
        return settings_fields(self._settings)

    def on[T, **P](
        self,
        event_type: type[T],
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
            raise ConfigurationError("Background.on() requires an event class")

        def register(handler: _Consumer[T, P]) -> _Consumer[T, P]:
            call = Invocation(handler, positional=True)
            self._handlers.setdefault(event_type, []).append(call)
            return handler

        return register

    @keyword_decorator("background.listener")
    def listener[**P](self) -> Callable[[_Handler[P]], _Handler[P]]:
        def register(handler: _Handler[P]) -> _Handler[P]:
            self._jobs.append(_Declaration(Invocation(handler)))
            return handler

        return register

    def every[**P](
        self, *, seconds: Option[float] | None, wakeup: Wakeup | None = None
    ) -> Callable[[_Handler[P]], _Handler[P]]:
        delay = declared_option(
            _disabled if seconds is None else seconds, positive_delay
        )
        signal = wakeup_invocation(wakeup)

        def register(handler: _Handler[P]) -> _Handler[P]:
            self._jobs.append(_Declaration(Invocation(handler), delay, signal))
            return handler

        return register

    def consume[T, **P](
        self,
        source: _Source[T],
        *,
        key: Callable[[T], Hashable] | None = None,
        concurrency: Option[int] = 1,
        poll_seconds: Option[float] = 1.0,
        wakeup: Wakeup | None = None,
        lease: Lease[T] | None = None,
    ) -> Callable[[_Consumer[T, P]], _Consumer[T, P]]:
        capacity = declared_option(concurrency, positive_concurrency)
        if key is not None and call_kind(key) != "sync":
            raise ConfigurationError("key must be a synchronous callable")
        claim = Invocation(source, positional=key is not None, role="source")
        delay = declared_option(poll_seconds, positive_delay)
        signal = wakeup_invocation(wakeup)

        def register(handler: _Consumer[T, P]) -> _Consumer[T, P]:
            call = Invocation(handler, positional=True)
            held = None if lease is None else DeclaredLease(lease, owner=call.name)
            self._jobs.append(
                _Declaration(call, delay, signal, claim, key, capacity, held)
            )
            return handler

        return register

    async def run(
        self, container: AsyncContainer, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
    ) -> None:
        plan = BackgroundPlan(BackgroundRun((self,), grace_seconds))
        plan.validate(container)
        await plan.run(container)

    def _plan(self) -> Iterable[_Declaration]:
        yield from self._jobs
        if self._source is None:
            return
        if not self._handlers:
            raise FeatureConfigurationError(
                "Background(source=...) requires at least one .on() handler"
            )
        yield _Declaration(
            _EventHandlers(self._source.name, self._handlers),
            self._poll_seconds,
            self._wakeup,
            self._source,
            concurrency=self._concurrency,
        )

    def _registered_handlers(self) -> Iterable[Callable[..., object]]:
        for declaration in self._jobs:
            if isinstance(declaration.handler, Invocation):
                yield declaration.handler.target


@dataclass(frozen=True, slots=True)
class BackgroundRun:
    groups: tuple[Background[object], ...]
    grace_seconds: float | Invocation | Setting
    leadership: Leadership | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.grace_seconds, Invocation | Setting):
            nonnegative_grace(self.grace_seconds)

    def validate(self, container: AsyncContainer | None) -> None:
        plan = BackgroundPlan(self)
        plan.validate(container)


@dataclass(frozen=True, slots=True, init=False)
class Worker:
    name: str
    background: tuple[Background[object], ...]
    routers: tuple[APIRouter, ...]
    grace_seconds: float | Invocation | Setting
    leadership: Leadership | None

    def __init__(
        self,
        name: str,
        *,
        background: Sequence[Background[object]] = (),
        leadership: DeclaredLeadership | None = None,
        grace_seconds: Option[float] = DEFAULT_GRACE_SECONDS,
        routers: Sequence[APIRouter] = (),
    ) -> None:
        worker_name = single_line_name(name, "worker")
        owner = f"worker {worker_name!r}"
        object.__setattr__(self, "name", worker_name)
        object.__setattr__(
            self,
            "background",
            unique_instances(
                sequence_items(background, f"{owner} background", kind="Background"),
                Background,
                f"{owner} background",
            ),
        )
        object.__setattr__(
            self,
            "routers",
            unique_instances(
                sequence_items(routers, f"{owner} routers", kind="APIRouter"),
                APIRouter,
                f"{owner} routers",
            ),
        )
        object.__setattr__(
            self,
            "grace_seconds",
            bind_option(
                declared_option(grace_seconds, nonnegative_grace),
                f"{owner} grace_seconds",
            ),
        )
        object.__setattr__(
            self,
            "leadership",
            None if leadership is None else Leadership(leadership, worker=worker_name),
        )

    def application(self) -> FastAPI:
        if not self.routers:
            return FastAPI(title=self.name, openapi_url=None)
        app = FastAPI(title=self.name)
        for router in self.routers:
            app.include_router(router)
        return app


class BackgroundPlan:
    def __init__(self, run: BackgroundRun, *, exits_on_failure: bool = False) -> None:
        jobs: list[_Declaration] = []
        for group in run.groups:
            jobs.extend(group._plan())
        self._jobs = tuple(jobs)
        self._grace_seconds = run.grace_seconds
        self._leadership = run.leadership
        self._worker_exit = WorkerExit() if exits_on_failure else None

    def validate(self, container: AsyncContainer | None) -> None:
        if container is not None and container.scope is not Scope.APP:
            raise FeatureConfigurationError(
                "Background handlers require an APP container"
            )
        for job in self._jobs:
            job.validate(container)
        if isinstance(self._grace_seconds, Invocation | Setting):
            self._grace_seconds.validate(container, Scope.APP)
        if self._leadership is not None:
            self._leadership.validate(container)

    def lifespan(self, container: AsyncContainer | None) -> ApplicationLifespan:
        @asynccontextmanager
        async def running(_app: FastAPI) -> AsyncGenerator[None]:
            async with self.open(container):
                yield

        return running

    @property
    def failed(self) -> bool:
        return self._worker_exit is not None and self._worker_exit.requested

    @asynccontextmanager
    async def open(self, container: AsyncContainer | None) -> AsyncGenerator[None]:
        worker_exit = self._worker_exit
        start: _Start = _Job.run_restarting
        if worker_exit is not None:
            start = partial(_Job.run_or_exit, worker_exit=worker_exit)

        group = await self._resolve(container, start)
        with nullcontext() if worker_exit is None else worker_exit.supervise():
            if self._leadership is None:
                async with group.running():
                    yield
                return
            term = group.lead(self._leadership)
            leading = asyncio.create_task(term, name=self._leadership.name)
            try:
                yield
            finally:
                leading.cancel()
                await asyncio.wait([leading])

    def finish(self) -> None:
        if self._worker_exit is not None:
            self._worker_exit.finish()

    async def run(self, container: AsyncContainer) -> None:
        group = await self._resolve(container, _Job.run)
        async with group.running() as tasks:
            if tasks:
                await asyncio.wait(tasks)

    async def _resolve(
        self, container: AsyncContainer | None, start: _Start
    ) -> _JobGroup:
        seconds = await resolved_option(
            self._grace_seconds, container, nonnegative_grace
        )
        jobs = [await declared.job(container) for declared in self._jobs]
        return _JobGroup(
            container,
            tuple(filter(None, jobs)),
            DEFAULT_GRACE_SECONDS if seconds is None else seconds,
            start,
        )


@dataclass(frozen=True, slots=True)
class _JobGroup:
    container: AsyncContainer | None
    jobs: tuple[_Job, ...]
    grace_seconds: float
    start: _Start

    async def lead(self, leadership: Leadership) -> None:
        while True:
            try:
                async with leadership.hold(self.container) as lost:
                    logger.info("Leadership %s acquired", leadership.name)
                    async with self.running():
                        await lost()
                logger.warning("Leadership %s lost", leadership.name)
            except Exception:
                logger.exception("Leadership %s failed", leadership.name)
            await asyncio.sleep(_RESTART_DELAY_SECONDS)

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[list[asyncio.Task[None]]]:
        shutdown = BackgroundShutdown(self.grace_seconds)
        tasks = []
        async with asyncio.TaskGroup() as group:
            for job in self.jobs:
                run = self.start(job, self.container, shutdown)
                tasks.append(group.create_task(run, name=job.name))
            try:
                yield tasks
            finally:
                await shutdown.stop()
                if tasks:
                    await asyncio.wait(tasks)


class _EventHandlers:
    def __init__(
        self, source: str, handlers: dict[type[object], list[Invocation]]
    ) -> None:
        self.name = source
        self.target = None
        self._handlers = {event: tuple(calls) for event, calls in handlers.items()}

    def validate(self, container: AsyncContainer | None, scope: Scope) -> None:
        for calls in self._handlers.values():
            for call in calls:
                call.validate(container, scope)

    async def invoke(
        self, container: AsyncContainer | None, *args: object, shutdown: Shutdown
    ) -> None:
        (event,) = args
        calls = self._handlers.get(type(event))
        if calls is None:
            raise FeatureConfigurationError(
                f"No background handler for {type(event).__qualname__} from {self.name}"
            )
        for call in calls:
            await call.invoke(container, event, shutdown=shutdown)


@dataclass(frozen=True, slots=True)
class _Declaration:
    handler: Invocation | _EventHandlers
    delay_seconds: float | Invocation | Setting | None = None
    wakeup: Invocation | SharedEvent | None = None
    source: Invocation | None = None
    key: Callable[[Any], Hashable] | None = None
    concurrency: int | Invocation | Setting = 1
    lease: DeclaredLease | None = None

    def __post_init__(self) -> None:
        owner = self.handler.name
        interval = "seconds" if self.source is None else "poll_seconds"
        object.__setattr__(
            self,
            "delay_seconds",
            bind_option(self.delay_seconds, f"{owner} {interval}"),
        )
        object.__setattr__(
            self, "concurrency", bind_option(self.concurrency, f"{owner} concurrency")
        )

    def validate(self, container: AsyncContainer | None) -> None:
        scope = Scope.APP if self.delay_seconds is None else Scope.REQUEST
        self.handler.validate(container, scope)
        for call in (self.source, self.wakeup, self.delay_seconds, self.concurrency):
            if isinstance(call, Invocation | SharedEvent | Setting):
                call.validate(container, Scope.APP)
        if self.lease is not None:
            self.lease.validate(container)

    async def job(self, container: AsyncContainer | None) -> _Job | None:
        delay = await resolved_option(self.delay_seconds, container, positive_delay)
        concurrency = await resolved_option(
            self.concurrency, container, positive_concurrency
        )
        lease = None if self.lease is None else await self.lease.resolve(container)
        if (
            concurrency is None
            or (delay is None) != (self.delay_seconds is None)
            or (lease is None) != (self.lease is None)
        ):
            logger.info("Background handler %s is disabled", self.handler.name)
            return None
        tracing = await JobTracing.resolve(container)
        start_span = (
            partial(tracing.start, "job", self.handler.name, None)
            if tracing is not None
            else None
        )
        return _Job(
            self.handler,
            delay,
            self.wakeup,
            self.source,
            self.key,
            concurrency,
            lease,
            start_span=start_span,
        )


@dataclass(frozen=True, slots=True)
class _Job:
    handler: Invocation | _EventHandlers
    delay_seconds: float | None = None
    wakeup: Invocation | SharedEvent | None = None
    source: Invocation | None = None
    key: Callable[[Any], Hashable] | None = None
    concurrency: int = 1
    lease: ClaimLease | None = None
    start_span: jobs.StartObserver | None = None

    @property
    def name(self) -> str:
        return self.handler.name

    async def run_restarting(
        self, container: AsyncContainer | None, shutdown: BackgroundShutdown
    ) -> None:
        while not shutdown.stopping:
            with jobs.job_context(self.name, self.handler.target) as run:
                try:
                    await self._start(container, shutdown, run)
                except Exception:
                    if not run.finish("error"):
                        logger.exception(
                            "Background listener %s failed and restarts", self.name
                        )
                    with shutdown.task():
                        await asyncio.sleep(_RESTART_DELAY_SECONDS)
                else:
                    return

    async def run_or_exit(
        self,
        container: AsyncContainer | None,
        shutdown: BackgroundShutdown,
        *,
        worker_exit: WorkerExit,
    ) -> None:
        with jobs.job_context(self.name, self.handler.target) as run:
            try:
                await self._start(container, shutdown, run)
            except Exception:
                if not run.finish("error"):
                    logger.exception(
                        "Background listener %s failed and stops the worker", self.name
                    )
                if not shutdown.stopping:
                    worker_exit.request()

    async def run(
        self, container: AsyncContainer | None, shutdown: BackgroundShutdown
    ) -> None:
        with jobs.job_context(self.name, self.handler.target) as run:
            await self._start(container, shutdown, run)

    async def invoke_scoped(
        self, container: AsyncContainer | None, *args: object, shutdown: Shutdown
    ) -> None:
        if container is None:
            await self.handler.invoke(None, *args, shutdown=shutdown)
        else:
            async with container(scope=Scope.REQUEST) as scoped:
                await self.handler.invoke(scoped, *args, shutdown=shutdown)

    async def _start(
        self,
        container: AsyncContainer | None,
        shutdown: BackgroundShutdown,
        run: jobs.JobRun,
    ) -> None:
        run.on_start = self.start_span
        with shutdown.task():
            if self.delay_seconds is None:
                assert isinstance(self.handler, Invocation)
                with (
                    shutdown.operation() if self.handler.cooperative else nullcontext()
                ):
                    run.start()
                    await self.handler.invoke(container, shutdown=shutdown.signal)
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
                group.create_task(
                    consumer.run(self.source, self.delay_seconds), name=self.name
                )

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
            with jobs.job_context(self.name, self.handler.target) as run:
                try:
                    with shutdown.operation():
                        run.on_start = self.start_span
                        run.start()
                        await self.invoke_scoped(container, shutdown=shutdown.signal)
                except Exception:
                    if not run.finish("error"):
                        logger.exception("Periodic task %s failed", self.name)
            if not shutdown.stopping:
                await _wait(signal, self.delay_seconds)


type _Start = Callable[
    [_Job, AsyncContainer | None, BackgroundShutdown], Coroutine[Any, Any, None]
]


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

    async def run(self, source: Invocation, delay_seconds: float) -> None:
        with self._shutdown.task():
            while not self._shutdown.stopping:
                with jobs.job_context(self._job.name, self._job.handler.target) as run:
                    try:
                        async with claim_deadline(run) as deadline:
                            await self._deliver(
                                source, delay_seconds, run, deadline=deadline
                            )
                    except Exception:
                        if not run.finish("error"):
                            logger.exception("Consumer %s failed", self._job.name)
                await asyncio.sleep(0)

    async def _deliver(
        self,
        source: Invocation,
        delay_seconds: float,
        run: jobs.JobRun,
        *,
        deadline: asyncio.Timeout,
    ) -> None:
        async with AsyncExitStack() as release, AsyncExitStack() as stack:
            async with self._lock:
                if self._idle:
                    await _wait(self._signal, delay_seconds)
                self._signal.clear()
                self._idle = True
                claimed_at = asyncio.get_running_loop().time()
                claim = self._claim(source)
                item = await stack.enter_async_context(claim)
                if item is None:
                    return
                release.enter_context(self._shutdown.operation())
                run.on_start = self._job.start_span
                run.start()
                if self._job.key is not None:
                    key = self._job.key(item)
                    if key in self._busy:
                        raise ConfigurationError(
                            f"{source.name} returned a key already in flight"
                        )
                    self._busy.add(key)
                    release.callback(self._busy.remove, key)
                release.callback(self._signal.set)
                self._idle = False
            lease = self._job.lease
            async with (
                nullcontext()
                if lease is None
                else lease.hold(self._container, item, deadline, claimed_at=claimed_at)
            ):
                await self._job.invoke_scoped(
                    self._container, item, shutdown=self._shutdown.signal
                )

    @asynccontextmanager
    async def _claim(self, source: Invocation) -> AsyncGenerator[Any]:
        args = () if self._job.key is None else (frozenset(self._busy),)
        result = await source.invoke(self._container, *args)
        if source.managed:
            async with result as item:
                yield item
        else:
            yield result


def _disabled() -> None:
    return None


def _validate_polling(
    source: Invocation | None,
    *,
    poll_seconds: Option[float],
    concurrency: Option[int],
    wakeup: Wakeup | None,
) -> None:
    polls = poll_seconds != 1.0 or concurrency != 1
    if source is None and (polls or wakeup is not None):
        raise FeatureConfigurationError("Background polling options require a source")


async def _wait(signal: asyncio.Event, seconds: float) -> None:
    if signal.is_set():
        await asyncio.sleep(0)
        return
    with suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await signal.wait()
