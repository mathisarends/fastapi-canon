from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import chain
from typing import Any, NamedTuple

from dishka import AsyncContainer, Scope
from fastapi import APIRouter, FastAPI
from fastapi.params import Depends

from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    qualified_name,
)
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    EXTERNAL_CONTAINER,
    CheckLog,
    Integration,
    IntegrationError,
    IntegrationRoute,
    RouteContext,
    attached_route,
)
from fastapi_canon.routing import (
    AuthenticationDependency,
    constituent_dependencies,
    mcp_groups,
    mcp_namespaces,
    outputs,
    supplied_types,
)
from fastapi_canon.routing.references import FieldRef
from fastapi_canon.traversal import iter_contract_routes

from .bindings import Availability, uses_external_container, websocket_injections
from .configuration import (
    CompositionConfig,
    composition_routers,
    gate_results,
    owned_routers,
)
from .installation import Installation
from .operations import APPLICATION, websocket_routes


def check_integration_routes(
    app: FastAPI,
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...],
    *,
    container: AsyncContainer | None,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    entries = _attached_entries(app, composition, routers)
    root = root_router(composition, routers)
    inherited = root.dependencies if root is not None else ()
    for owner, path, mounted in entries:
        dependencies = getattr(mounted, "dependencies", ())
        if isinstance(mounted, IntegrationRoute):
            dependencies = (*inherited, *dependencies)
        _check_route(
            _AttachedEntry(owner, path, mounted),
            composition.all_integrations,
            dependencies=dependencies,
            container=container,
            external=external,
            available=available,
            log=log,
        )


def skipped_provider_checks(
    app: FastAPI,
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...],
    *,
    reason: str,
) -> tuple[CheckResult, ...]:
    names: list[str] = []
    for entry in _attached_entries(app, composition, routers):
        names.extend(entry.route.provider_checks(entry.owner, entry.path))
    if composition.mcp is not None:
        for feature, router in owned_routers(composition):
            names.extend(
                f"providers.mcp:{feature.name}:{namespace}"
                for namespace in mcp_namespaces((router,))
            )
    return tuple(CheckResult(name, "skipped", reason) for name in dict.fromkeys(names))


def check_later_routes(app: FastAPI, installed: Installation) -> CheckReport:
    known = {id(entry.route) for entry in installed.contract_routes}
    log = CheckLog([], [])
    for path, route in iter_contract_routes(app.router.routes, include_mounts=False):
        if (
            id(getattr(route, "original_route", route)) in known
            or attached_route(getattr(route, "endpoint", None)) is None
        ):
            continue
        dependencies = getattr(route, "dependencies", ())
        supplied = supplied_types(dependencies, operation=path)
        _check_route(
            _AttachedEntry(APPLICATION, path, route),
            installed.integrations,
            dependencies=dependencies,
            container=installed.container,
            external=uses_external_container(app, installed.container),
            available=Availability(
                installed.container, installed.gate_types | supplied
            ),
            log=log,
        )
    return CheckReport(tuple(log.issues), tuple(log.results))


def declares_native_sockets(routers: Sequence[APIRouter]) -> bool:
    return any(any(_native_routes(router)) for router in routers)


def check_native_sockets(
    routers: Sequence[APIRouter],
    description: CompositionInfo,
    *,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    owners: dict[str, str] = {}
    for feature in description.features:
        owners.update((op.path, feature.name) for op in feature.websocket_operations)
    for router in routers:
        for path, route in _native_routes(router):
            owner = owners.get(path, APPLICATION)
            name = f"providers.websocket:{owner}:{path}:{route.name}"
            dependencies = websocket_injections(route)
            if dependencies and external:
                log.record(CheckResult(name, "skipped", EXTERNAL_CONTAINER))
                continue
            supplied = supplied_types(
                getattr(route, "dependencies", ()), operation=path
            )
            missing = [
                qualified_name(key.type_hint)
                for key in dependencies
                if not available(supplied, key, Scope.SESSION)
            ]
            for qualified in missing:
                log.report(
                    CheckIssue(
                        "canon.providers.E002",
                        f"Native WebSocket route {path!r} injects {qualified} without "
                        "an APP/SESSION binding",
                        "Register the service at APP or SESSION scope, use "
                        "Inject[Scoped[T]] with .open(), or declare the route with "
                        "@router.socket for REQUEST services.",
                        feature_names=(owner,),
                        locations=(f"WEBSOCKET {path} ({route.name})", qualified),
                    )
                )
            log.record(CheckResult(name, "failed" if missing else "passed"))


def root_router(
    composition: CompositionConfig, routers: tuple[APIRouter, ...] | None
) -> APIRouter | None:
    if composition.router_factory is None or not routers:
        return None
    return routers[0]


@dataclass(frozen=True, slots=True)
class GateTypes:
    supplied: frozenset[type] = frozenset()
    per_call: frozenset[type] = frozenset()
    references: tuple[tuple[str, FieldRef], ...] = ()


def gate_types(
    composition: CompositionConfig,
    routers: tuple[APIRouter, ...],
    root: APIRouter | None,
) -> GateTypes:
    supplied: set[type] = set()
    per_call: set[type] = set()
    references: dict[str, FieldRef] = {}
    bindings = partial(_gate_bindings, references=references)
    inherited = root.dependencies if root is not None else ()
    for feature in composition.all_features:
        for part in feature.all_integrations:
            if isinstance(part, IntegrationRoute):
                dependencies = (*inherited, *getattr(part, "dependencies", ()))
                path = getattr(part, "path", feature.name)
                supplied |= bindings(dependencies, operation=path)
    for router in routers:
        for path, route in iter_contract_routes(router.routes, include_mounts=False):
            dependencies = (*router.dependencies, *getattr(route, "dependencies", ()))
            supplied |= bindings(dependencies, operation=path)
            integration = attached_route(getattr(route, "endpoint", None))
            operations = getattr(integration, "operation_gates", {})
            for name, gates in operations.items():
                operation = f"{path} ({name})"
                supplied |= bindings((*dependencies, *gates), operation=operation)
                per_call.update(
                    bindings(
                        tuple(
                            gate
                            for gate in gates
                            if not isinstance(gate, AuthenticationDependency)
                        ),
                        operation=operation,
                    )
                )
    for label, gates in _mcp_gates(composition, root):
        supplied |= bindings(gates, operation=label)
    return GateTypes(
        frozenset(supplied), frozenset(per_call), tuple(references.items())
    )


def reject_unmatched_gates(
    composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> None:
    results = gate_results(composition.overrides)
    if not results:
        return
    required = _required_gates(composition, routers)
    for result in results:
        if result.step.dependency not in required:
            raise IntegrationError(
                "canon.providers.E001",
                f"override replaces gate {result.name!r}, which no operation requires",
                "Override a gate that a router, route or WebSocket lists in "
                "requires=, or remove the override.",
            )


def _gate_bindings(
    dependencies: Sequence[Depends], *, operation: str, references: dict[str, FieldRef]
) -> frozenset[type]:
    supplied_types(dependencies, operation=operation)
    steps = constituent_dependencies(dependencies)
    for step in steps:
        if isinstance(step, AuthenticationDependency) and step.credential is not None:
            credential = step.credential
            field = credential.reference
            if (
                field is not None
                and references.setdefault(credential.scheme_name, field) != field
            ):
                raise FeatureConfigurationError(
                    f"Ambiguous credential reference {field.label}"
                )
    return frozenset(chain.from_iterable(map(outputs, steps)))


def _required_gates(
    composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> frozenset[object]:
    declared = composition if composition.declared is None else composition.declared
    required: set[object] = set()
    if declared.router_factory is not None:
        required.update(declared.router_factory().dependencies)
    routers = (*routers, *composition_routers(declared))
    for feature in declared.all_features:
        for part in feature.all_integrations:
            if isinstance(part, IntegrationRoute):
                required.update(getattr(part, "dependencies", ()))
    for router in routers:
        required.update(router.dependencies)
        for _, route in iter_contract_routes(router.routes, include_mounts=False):
            required.update(getattr(route, "dependencies", ()))
            integration = attached_route(getattr(route, "endpoint", None))
            for gates in getattr(integration, "operation_gates", {}).values():
                required.update(gates)
    for _, gates in _mcp_gates(declared, None):
        required.update(gates)
    return constituent_dependencies(required)


def _mcp_gates(
    composition: CompositionConfig, root: APIRouter | None
) -> list[tuple[str, tuple[Depends, ...]]]:
    if composition.mcp is None:
        return []
    routers = composition_routers(composition) if root is None else (root,)
    gates: list[tuple[str, tuple[Depends, ...]]] = []
    for group in mcp_groups(routers):
        gates.extend(
            (operation.label, group.dependencies(operation))
            for operation in group.operations
        )
    return gates


def _attached_entries(
    app: FastAPI, composition: CompositionConfig, routers: tuple[APIRouter, ...]
) -> list[_AttachedEntry]:
    entries = [
        _AttachedEntry(APPLICATION, path, route)
        for path, route in iter_contract_routes(app.router.routes, include_mounts=False)
        if attached_route(getattr(route, "endpoint", None)) is not None
    ]
    owners: list[str] = []
    for feature, router in owned_routers(composition):
        owners.extend(
            feature.name
            for _, route in iter_contract_routes(router.routes, include_mounts=False)
            if attached_route(getattr(route, "endpoint", None)) is not None
        )
    if owners:
        wrapper = APIRouter(prefix=app.router.prefix)
        for router in routers:
            wrapper.include_router(router)
        effective = [
            (path, route)
            for path, route in iter_contract_routes(
                wrapper.routes, include_mounts=False
            )
            if attached_route(getattr(route, "endpoint", None)) is not None
        ]
        entries.extend(
            _AttachedEntry(owner, path, mounted)
            for owner, (path, mounted) in zip(owners, effective, strict=True)
        )
    for feature in composition.all_features:
        entries.extend(
            _AttachedEntry(feature.name, getattr(part, "path", ""), part)
            for part in feature.all_integrations
            if isinstance(part, IntegrationRoute)
        )
    return entries


class _AttachedEntry(NamedTuple):
    owner: str
    path: str
    mounted: Any

    @property
    def route(self) -> IntegrationRoute:
        if isinstance(self.mounted, IntegrationRoute):
            return self.mounted
        route = attached_route(self.mounted.endpoint)
        assert route is not None
        return route


def _check_route(
    entry: _AttachedEntry,
    integrations: tuple[Integration, ...],
    *,
    dependencies: Sequence[Depends],
    container: AsyncContainer | None,
    external: bool,
    available: Availability,
    log: CheckLog,
) -> None:
    owner, path, mounted = entry
    route = entry.route
    enabled: dict[object, Integration] = {type(item): item for item in integrations}
    context = RouteContext(
        feature=owner,
        path=path,
        container=container,
        external_container=external,
        available=partial(available, supplied_types(dependencies, operation=path)),
        dependencies=dependencies,
        integration=enabled.get(getattr(mounted, "integration", None)),
        log=log,
    )
    route.check(context)
    for integration in integrations:
        integration.check_route(route, context)


def _native_routes(router: APIRouter) -> Iterator[tuple[str, Any]]:
    for path, route in websocket_routes(router):
        if attached_route(getattr(route, "endpoint", None)) is None:
            yield path, route
