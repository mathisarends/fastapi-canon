from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from types import MappingProxyType

from starlette.concurrency import run_in_threadpool

from fastapi_canon.dependency_graph import DependencyCache
from fastapi_canon.error import AnyError
from fastapi_canon.errors import ConfigurationError

from .injection import GateScope, GateValues, bind_gate_values
from .steps import (
    AlternativeDependency,
    AuthenticationDependency,
    Branch,
    Candidate,
    GateResult,
    Resolve,
    ValueDependency,
)


@dataclass(frozen=True, slots=True)
class _Denial:
    problem: AnyError
    credential_only: bool = False


@dataclass(frozen=False, slots=True)
class _Context:
    scope: GateScope | None
    argument: Callable[[str], object]
    resolve: Resolve
    contextual: Mapping[type, object]
    deadline: float | None = None

    async def call(
        self,
        item: Candidate,
        values: GateValues,
        resolve: Resolve,
        *,
        cache: DependencyCache,
    ) -> object:
        check = item.step.check
        inputs = {key: self.argument(key) for key in item.arguments}
        if self.scope is not None:
            connection = self.scope.connection
            app = connection.scope.get("app")
            override = getattr(app, "dependency_overrides", {}).get(check)
            if isinstance(override, GateResult):
                return override()
            await _request_inputs(
                item, self.scope, inputs, resolve=resolve, cache=cache
            )
        for key, service in item.injected:
            inputs[key] = (
                values.get(service) if service in values else await resolve(service)
            )
        if inspect.iscoroutinefunction(check):
            result: object = await check(**inputs)
            return result
        return await run_in_threadpool(check, **inputs)


async def choose(
    choice: AlternativeDependency,
    arguments: Mapping[str, object],
    values: GateValues,
    *,
    scope: GateScope | None,
    resolve: Resolve,
    contextual: Mapping[type, object] = MappingProxyType({}),
) -> None:
    context = _Context(scope, arguments.__getitem__, resolve, contextual)
    denied = await _decide(choice, context, values)
    if denied is not None:
        raise denied.problem.error()
    if (
        scope is not None
        and context.deadline is not None
        and (scope.expires_at is None or context.deadline < scope.expires_at)
    ):
        scope.expires_at = context.deadline


async def _request_inputs(
    item: Candidate,
    scope: GateScope,
    inputs: dict[str, object],
    *,
    resolve: Resolve,
    cache: DependencyCache,
) -> None:
    connection = scope.connection
    if item.dependencies is not None:
        resolved = await item.dependencies.resolve(connection, resolve, cache)
        inputs.update(resolved.arguments)
    if item.connection is not None:
        inputs[item.connection] = connection
    dependency = item.step.dependency
    if (
        isinstance(dependency, AuthenticationDependency)
        and dependency.credential is not None
    ):
        inputs[dependency.credential.name] = await dependency.credential(connection)


async def _decide(
    choice: AlternativeDependency, context: _Context, values: GateValues
) -> _Denial | None:
    previous = context.deadline
    denied = None
    credential_only = False
    for branch in choice.branches:
        if credential_only and not _requires_credential(branch):
            continue
        local = GateValues(values)
        denied = await _evaluate(branch, context, local)
        if denied is None:
            for service in choice.guaranteed:
                values.bind(service, choice.source, local.get(service))
            return None
        credential_only = credential_only or denied.credential_only
        context.deadline = previous
    assert denied is not None
    return _Denial(denied.problem, credential_only=credential_only)


def _requires_credential(branch: Branch) -> bool:
    for item in branch:
        match item.step.dependency:
            case AuthenticationDependency(credential=credential) if (
                credential is not None
            ):
                return True
            case AlternativeDependency(branches=branches) if all(
                _requires_credential(nested) for nested in branches
            ):
                return True
    return False


async def _evaluate(
    branch: Branch, context: _Context, values: GateValues
) -> _Denial | None:
    async with AsyncExitStack() as stack:
        resolve = context.resolve
        isolated = False
        cache: DependencyCache = {}
        for item in branch:
            step = item.step
            dependency = step.dependency
            if (missing := _missing(dependency, context.scope)) is not None:
                return _Denial(missing, credential_only=True)
            if isinstance(dependency, AlternativeDependency):
                denied = await _decide(dependency, context, values)
                if denied is not None:
                    return denied
                isolated = False
                cache.clear()
                continue
            needs_services = item.injected or item.dependencies is not None
            if not isolated and needs_services and context.scope is not None:
                resolve = await _services(context, stack, values)
                isolated = True
            result = await context.call(item, values, resolve, cache=cache)
            if isinstance(dependency, ValueDependency):
                values.bind(dependency.value_type, step.check, result)
                _expiry(dependency, result, context)
                isolated = False
                cache.clear()
            elif result is False:
                assert step.denied is not None
                return _Denial(step.denied)
            elif result is not True:
                raise ConfigurationError("A boolean gate must return True or False")
        return None


def _missing(dependency: object, scope: GateScope | None) -> AnyError | None:
    if scope is None or not isinstance(dependency, AuthenticationDependency):
        return None
    credential = dependency.credential
    if credential is None or not credential.missing(scope.connection):
        return None
    app = scope.connection.scope.get("app")
    override = getattr(app, "dependency_overrides", {}).get(dependency.source)
    return None if isinstance(override, GateResult) else credential.denied


async def _services(
    context: _Context, stack: AsyncExitStack, values: GateValues
) -> Resolve:
    assert context.scope is not None
    connection = context.scope.connection
    app = connection.scope.get("app")
    factory = getattr(getattr(app, "state", None), "canon_gate_branch", None)
    if factory is None or not values.branch_values:
        return context.resolve
    container = await stack.enter_async_context(factory(connection, values))

    async def resolve(service: type) -> object:
        if service in context.contextual:
            return context.contextual[service]
        value = await container.get(service)
        return bind_gate_values(value, values)

    return resolve


def _expiry(dependency: ValueDependency, result: object, context: _Context) -> None:
    if (
        isinstance(dependency, AuthenticationDependency)
        and dependency.expires_at is not None
        and context.scope is not None
        and context.scope.connection.scope["type"] == "websocket"
    ):
        deadline = dependency.expires_at(result)
        if context.deadline is None or deadline < context.deadline:
            context.deadline = deadline
