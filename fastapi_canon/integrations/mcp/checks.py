from collections.abc import Iterator, Sequence
from typing import NamedTuple

from dishka import DependencyKey, Scope
from fastmcp import FastMCP
from fastmcp.resources import Resource, ResourceTemplate
from fastmcp.tools import Tool
from fastmcp.utilities.components import FastMCPComponent

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.error import AnyError
from fastapi_canon.error.broad import broad_error_issue
from fastapi_canon.integration import IntegrationContext
from fastapi_canon.routing import gate_names

from .dependencies import injected_types
from .operations import DeclaredMount
from .server import McpServer
from .tool_errors import mapped_errors


def check_dependencies(
    context: IntegrationContext, mounts: Sequence[DeclaredMount]
) -> None:
    checked: dict[_Namespace, list[FastMCP]] = {}
    for mount in mounts:
        for namespace, server in _servers(mount.server, mount.namespace or ""):
            checked.setdefault(_Namespace(mount.feature, namespace), []).append(server)
    for owner, servers in checked.items():
        _check_namespace(context, servers, feature=owner.feature, namespace=owner.name)


def check_errors(context: IntegrationContext, mounts: Sequence[DeclaredMount]) -> None:
    for mount in mounts:
        feature = mount.feature
        errors: dict[AnyError, None] = {}
        for _, server in _servers(mount.server, mount.namespace or ""):
            if isinstance(server, McpServer):
                errors.update(dict.fromkeys(server.raises))
                for component in server.components:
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


class _Namespace(NamedTuple):
    feature: str
    name: str


def _servers(server: FastMCP, namespace: str) -> Iterator[tuple[str, FastMCP]]:
    yield namespace, server
    if isinstance(server, McpServer):
        for name, child in server.mounted:
            yield from _servers(
                child,
                namespace if name is None else f"{namespace}_{name}".lstrip("_"),
            )


def _check_namespace(
    context: IntegrationContext,
    servers: list[FastMCP],
    *,
    feature: str,
    namespace: str,
) -> None:
    name = f"mcp.dependencies:{feature}:{namespace}"
    failed = False
    inspected = True
    for server in servers:
        if not isinstance(server, McpServer):
            inspected = False
            continue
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
    if failed:
        context.record(CheckResult(name, "failed"))
    elif inspected:
        context.record(CheckResult(name, "passed"))
    else:
        context.record(CheckResult(name, "skipped"))


def _label(component: FastMCPComponent) -> str:
    match component:
        case Tool():
            return f"tool {component.name!r}"
        case Resource():
            return f"resource {str(component.uri)!r}"
        case ResourceTemplate():
            return f"resource {component.uri_template!r}"
        case _:
            return f"prompt {component.name!r}"
