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
    Iterator,
)
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from itertools import chain
from typing import Any, Concatenate

from dishka import AsyncContainer, Scope

from fastapi_canon.errors import (
    ConfigurationError,
    FeatureConfigurationError,
)
from fastapi_canon.integrations.base import JobTracing
from fastapi_canon.logging import jobs
from fastapi_canon.routing import keyword_decorator

from .invocation import (
    GraceSeconds,
    Invocation,
    Option,
    Setting,
    SharedEvent,
    Wakeup,
    bind_option,
    call_kind,
    declared_option,
    nonnegative_grace,
    option_dependencies,
    optional_invocation,
    positive_concurrency,
    positive_delay,
    resolved_option,
    wakeup_invocation,
)
from .leadership import DeclaredLeadership, Election, Leadership
from .lease import ClaimLease, DeclaredLease, Lease, claim_deadline
from .shutdown import BackgroundShutdown, Shutdown
from .worker_exit import WorkerExit

logger = logging.getLogger(__name__)

DEFAULT_GRACE_SECONDS = 5.0
_RESTART_DELAY_SECONDS = 1

type _Handler[**P] = Callable[P, Awaitable[None]]
type _Consumer[T, **P] = Callable[Concatenate[T, P], Awaitable[None]]
type _Source[T] = Callable[..., Awaitable[T | None] | AsyncIterator[T | None]]


class Background:
    def __init__(
        self,
        *,
        leadership: DeclaredLeadership | None = None,
        source: _Source[object] | None = None,
        poll_seconds: Option[float] = 1.0,
        concurrency: Option[int] = 1,
        wakeup: Wakeup | None = None,
    ) -> None:
        self._leadership = None if leadership is None else Leadership(leadership)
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
        if self._leadership is not None:
            raise FeatureConfigurationError(
                "Background.run() does not elect a leader. Run the group in a Worker."
            )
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
    groups: tuple[Background, ...]
    grace_seconds: GraceSeconds

    def __post_init__(self) -> None:
        if not isinstance(self.grace_seconds, Invocation | Setting):
            nonnegative_grace(self.grace_seconds)

    @property
    def dependencies(self) -> tuple[Any, ...]:
        return tuple(BackgroundPlan(self).dependencies) if self.groups else ()

    def validate(self, container: AsyncContainer | None) -> None:
        plan = BackgroundPlan(self)
        plan.validate(container)


class BackgroundPlan:
    def __init__(self, run: BackgroundRun, *, exits_on_failure: bool = False) -> None:
        self._jobs: dict[Leadership | None, tuple[_Declaration, ...]] = {None: ()}
        for group in run.groups:
            shared = self._jobs.get(group._leadership, ())
            self._jobs[group._leadership] = (*shared, *group._plan())
        self._grace_seconds = run.grace_seconds
        self._worker_exit = WorkerExit() if exits_on_failure else None

    def validate(self, container: AsyncContainer | None) -> None:
        if container is not None and container.scope is not Scope.APP:
            raise FeatureConfigurationError(
                "Background handlers require an APP container"
            )
        for leadership, declared in self._jobs.items():
            if leadership is not None:
                leadership.validate(container)
            for job in declared:
                job.validate(container)
        if isinstance(self._grace_seconds, Invocation | Setting):
            self._grace_seconds.validate(container, Scope.APP)

    @property
    def dependencies(self) -> Iterator[Any]:
        for leadership, declared in self._jobs.items():
            if leadership is not None:
                yield from leadership.dependencies
            for job in declared:
                yield from job.dependencies
        yield from option_dependencies(self._grace_seconds)

    @property
    def failure(self) -> Exception | None:
        return None if self._worker_exit is None else self._worker_exit.failure

    @asynccontextmanager
    async def open(self, container: AsyncContainer | None) -> AsyncGenerator[None]:
        worker_exit = self._worker_exit
        start: _Start = _Job.run_restarting
        if worker_exit is not None:
            start = partial(_Job.run_or_exit, worker_exit=worker_exit)

        seconds = await self._grace(container)
        everywhere = await self._resolve(None, container, start, seconds=seconds)
        elections: list[Election] = []
        for leadership in self._jobs:
            if leadership is not None:
                group = await self._resolve(
                    leadership, container, start, seconds=seconds
                )
                elections.append(partial(leadership.lead, container, group.running))
        with nullcontext() if worker_exit is None else worker_exit.supervise():
            async with everywhere.running(elections):
                yield

    def finish(self) -> None:
        if self._worker_exit is not None:
            self._worker_exit.finish()

    async def run(self, container: AsyncContainer) -> None:
        seconds = await self._grace(container)
        group = await self._resolve(None, container, _Job.run, seconds=seconds)
        async with group.running() as tasks:
            if tasks:
                await asyncio.wait(tasks)

    async def _grace(self, container: AsyncContainer | None) -> float:
        seconds = await resolved_option(
            self._grace_seconds, container, nonnegative_grace
        )
        return DEFAULT_GRACE_SECONDS if seconds is None else seconds

    async def _resolve(
        self,
        leadership: Leadership | None,
        container: AsyncContainer | None,
        start: _Start,
        *,
        seconds: float,
    ) -> _JobGroup:
        jobs = [await declared.job(container) for declared in self._jobs[leadership]]
        return _JobGroup(
            container,
            tuple(filter(None, jobs)),
            seconds,
            start,
        )


@dataclass(frozen=True, slots=True)
class _JobGroup:
    container: AsyncContainer | None
    jobs: tuple[_Job, ...]
    grace_seconds: float
    start: _Start

    @asynccontextmanager
    async def running(
        self, elections: Iterable[Election] = ()
    ) -> AsyncGenerator[list[asyncio.Task[None]]]:
        shutdown = BackgroundShutdown(self.grace_seconds)
        tasks = []
        async with asyncio.TaskGroup() as group:
            for job in self.jobs:
                run = self.start(job, self.container, shutdown)
                tasks.append(group.create_task(run, name=job.name))
            for elect in elections:
                tasks.append(group.create_task(elect(shutdown)))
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

    @property
    def dependencies(self) -> tuple[Any, ...]:
        calls = chain.from_iterable(self._handlers.values())
        return tuple(option_dependencies(*calls))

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

    @property
    def dependencies(self) -> Iterator[Any]:
        yield from self.handler.dependencies
        yield from option_dependencies(
            self.source, self.wakeup, self.delay_seconds, self.concurrency
        )
        if self.lease is not None:
            yield from self.lease.dependencies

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
            except Exception as error:
                if not run.finish("error"):
                    logger.exception(
                        "Background listener %s failed and stops the worker", self.name
                    )
                if not shutdown.stopping:
                    worker_exit.request(error)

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
