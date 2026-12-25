from collections.abc import Sequence
from typing import NamedTuple

from dishka import DependencyKey, Scope
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.tools import Tool
from fastmcp.utilities.components import FastMCPComponent

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.error import AnyError
from fastapi_canon.error.broad import broad_error_issue
from fastapi_canon.integration import IntegrationContext
from fastapi_canon.routing import gate_names

from .dependencies import injected_types
from .operations import DUPLICATE_NAME, DUPLICATE_NAME_HINT, DeclaredMount
from .server import OperationServer, local_components
from .tool_errors import mapped_errors


def check_dependencies(
    context: IntegrationContext, mounts: Sequence[DeclaredMount]
) -> None:
    checked: dict[_Namespace, list[OperationServer]] = {}
    for mount in mounts:
        if isinstance(mount.server, OperationServer):
            owner = _Namespace(mount.feature, mount.namespace or "")
            checked.setdefault(owner, []).append(mount.server)
    for owner, servers in checked.items():
        _check_namespace(context, servers, feature=owner.feature, namespace=owner.name)


def check_names(context: IntegrationContext, mounts: Sequence[DeclaredMount]) -> None:
    owners: dict[_ExposedName, _Owner] = {}
    failed = False
    for mount in mounts:
        if mount.server.transforms or mount.server.local_provider.transforms:
            continue
        for component in local_components(mount.server):
            kind, name = _identity(component)
            exposed = _ExposedName(
                kind, _exposed_name(component, mount.namespace), component.version
            )
            owner = _Owner(mount.feature, f"{name!r} on {mount.declaration}")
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


def check_errors(context: IntegrationContext, mounts: Sequence[DeclaredMount]) -> None:
    for mount in mounts:
        feature = mount.feature
        errors: dict[AnyError, None] = {}
        if isinstance(mount.server, OperationServer):
            for component in mount.server.components:
                handler = getattr(component, "fn", None)
                errors.update(dict.fromkeys(mapped_errors(handler)))
        for error in errors:
            issue = broad_error_issue(error, feature_names=(feature,))
            if issue is not None and issue not in context.log.issues:
                context.report(issue)


def check_authentication(context: IntegrationContext, path: str) -> None:
    root = context.root_router
    gates = gate_names(root.dependencies) if root is not None else ()
    if gates:
        context.report(
            CheckIssue(
                "canon.mcp.W001",
                f"The root router requires {', '.join(gates)}, but the MCP mount "
                f"at {path} has no authentication",
                "Pass Mcp(auth=...) or Mcp(auth_factory=...).",
                severity="warning",
                feature_names=tuple(
                    dict.fromkeys(feature for feature, _ in context.parts)
                ),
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


def _check_namespace(
    context: IntegrationContext,
    servers: list[OperationServer],
    *,
    feature: str,
    namespace: str,
) -> None:
    name = f"mcp.dependencies:{feature}:{namespace}"
    failed = False
    for server in servers:
        for component in server.components:
            for dependency in injected_types(getattr(component, "fn", None)):
                if context.available(DependencyKey(dependency, ""), Scope.REQUEST):
                    continue
                failed = True
                label = _label(component)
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
    if namespace is None:
        return name
    if not isinstance(component, Resource | ResourceTemplate):
        return f"{namespace}_{name}"
    scheme, separator, path = name.partition("://")
    return f"{scheme}{separator}{namespace}/{path}" if separator else name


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
