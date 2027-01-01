from collections.abc import Iterator, Sequence
from itertools import chain
from typing import NamedTuple

from dishka import DependencyKey, Scope
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.tools import Tool
from fastmcp.utilities.components import FastMCPComponent

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.error import AnyError
from fastapi_canon.error.broad import broad_error_issue
from fastapi_canon.integrations.base import IntegrationContext
from fastapi_canon.routing import gate_names

from .components import OperationServer, local_components
from .dependencies import injected_types
from .operations import (
    DUPLICATE_NAME,
    DUPLICATE_NAME_HINT,
    OperationSource,
    exposed_name,
    exposed_uri,
)
from .tool_errors import mapped_errors


def check_dependencies(
    context: IntegrationContext, sources: Sequence[OperationSource]
) -> None:
    checked: dict[_Namespace, list[tuple[str, Sequence[object]]]] = {}
    for source in sources:
        owner = _Namespace(source.feature, source.namespace or "")
        if isinstance(source.server, OperationServer):
            checked.setdefault(owner, []).extend(
                (_label(component), injected_types(getattr(component, "fn", None)))
                for component in source.server.components
            )
        if source.gate is not None:
            checked.setdefault(owner, []).append(
                ("mount", source.gate.admission.services)
            )
    for owner, bindings in checked.items():
        _check_namespace(context, bindings, feature=owner.feature, namespace=owner.name)


def check_names(
    context: IntegrationContext, sources: Sequence[OperationSource]
) -> None:
    owners: dict[_ExposedName, _Owner] = {}
    failed = False
    for source in sources:
        if source.server.transforms or source.server.local_provider.transforms:
            continue
        for component in local_components(source.server):
            kind, name = _identity(component)
            exposed = _ExposedName(
                kind, _exposed_name(component, source.namespace), component.version
            )
            owner = _Owner(source.feature, f"{name!r} on {source.declaration}")
            previous = owners.setdefault(exposed, owner)
            if previous is owner:
                continue
            failed = True
            locations = (previous.location, owner.location)
            context.report(
                CheckIssue(
                    DUPLICATE_NAME,
                    f"Duplicate MCP {kind} {exposed.name!r}: {' and '.join(locations)}",
                    DUPLICATE_NAME_HINT,
                    feature_names=tuple(
                        dict.fromkeys((previous.feature, owner.feature))
                    ),
                    locations=locations,
                )
            )
    context.record(CheckResult("mcp.names", "failed" if failed else "passed"))


def check_errors(
    context: IntegrationContext, sources: Sequence[OperationSource]
) -> None:
    for source in sources:
        feature = source.feature
        errors: dict[AnyError, None] = {}
        if source.gate is not None:
            errors.update(dict.fromkeys(source.gate.errors))
        if isinstance(source.server, OperationServer):
            for component in source.server.components:
                handler = getattr(component, "fn", None)
                errors.update(dict.fromkeys(mapped_errors(handler)))
        for error in errors:
            issue = broad_error_issue(error, feature_names=(feature,))
            if issue is not None and issue not in context.log.issues:
                context.report(issue)


def check_authentication(context: IntegrationContext, path: str) -> None:
    for owner, gates, features in _bypassed_gates(context):
        context.report(
            CheckIssue(
                "canon.mcp.W001",
                f"{owner} requires {', '.join(gates)}, but the MCP endpoint "
                f"at {path} has no authentication",
                "Set McpMount(requires=...) or pass Mcp(auth=...).",
                severity="warning",
                feature_names=features,
                locations=(f"MCP {path}",),
            )
        )


class _Identity(NamedTuple):
    kind: str
    name: str


class _ExposedName(NamedTuple):
    kind: str
    name: str
    version: str | None


class _Owner(NamedTuple):
    feature: str
    location: str


class _Namespace(NamedTuple):
    feature: str
    name: str


class _BypassedGates(NamedTuple):
    owner: str
    gates: tuple[str, ...]
    features: tuple[str, ...]


def _bypassed_gates(context: IntegrationContext) -> Iterator[_BypassedGates]:
    mounting = tuple(
        dict.fromkeys(feature for feature, mount in context.parts if not mount.requires)
    )
    if not mounting or context.application_steps:
        return
    root = context.root_router
    shared = gate_names(root.dependencies) if root is not None else ()
    if shared:
        yield _BypassedGates("The root router", shared, mounting)
    else:
        for feature in mounting:
            routers = (
                router for name, router in context.feature_routers if name == feature
            )
            gates = gate_names(
                chain.from_iterable(router.dependencies for router in routers)
            )
            if gates:
                owner = f"A router of feature {feature!r}"
                yield _BypassedGates(owner, gates, (feature,))


def _check_namespace(
    context: IntegrationContext,
    bindings: list[tuple[str, Sequence[object]]],
    *,
    feature: str,
    namespace: str,
) -> None:
    name = f"providers.mcp:{feature}:{namespace}"
    failed = False
    for label, dependencies in bindings:
        for dependency in dependencies:
            if context.available(DependencyKey(dependency, ""), Scope.REQUEST):
                continue
            failed = True
            qualified = qualified_name(dependency)
            context.report(
                CheckIssue(
                    "canon.providers.E008",
                    f"MCP {label} in namespace {namespace!r} injects "
                    f"{qualified} without an APP/SESSION/REQUEST binding",
                    "Register the default-component service in a feature provider.",
                    feature_names=(feature,),
                    locations=(f"MCP {namespace} ({label})", qualified),
                )
            )
    context.record(CheckResult(name, "failed" if failed else "passed"))


def _exposed_name(component: FastMCPComponent, namespace: str | None) -> str:
    name = _identity(component).name
    if isinstance(component, Resource | ResourceTemplate):
        return exposed_uri(name, namespace)
    return exposed_name(name, namespace)


def _label(component: FastMCPComponent) -> str:
    kind, name = _identity(component)
    return f"{kind} {name!r}"


def _identity(component: FastMCPComponent) -> _Identity:
    match component:
        case Tool():
            return _Identity("tool", component.name)
        case Resource():
            return _Identity("resource", str(component.uri))
        case ResourceTemplate():
            return _Identity("resource", component.uri_template)
        case _:
            return _Identity("prompt", component.name)
