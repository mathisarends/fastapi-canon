from collections.abc import Iterator

from dishka import DependencyKey, Scope
from fastmcp import FastMCP

from fastapi_canon.diagnostics import CheckIssue, CheckResult, qualified_name
from fastapi_canon.integration import IntegrationContext
from fastapi_canon.routing import gate_names

from .server import McpServer


def check_dependencies(context: IntegrationContext) -> None:
    for feature, mount in context.parts:
        for namespace, server in _servers(mount.server, mount.namespace):
            _check_server(context, server, feature=feature, namespace=namespace)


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
                locations=(f"MCP {path}",),
            )
        )


def _servers(server: FastMCP, namespace: str) -> Iterator[tuple[str, FastMCP]]:
    yield namespace, server
    if isinstance(server, McpServer):
        for name, child in server.mounted:
            yield from _servers(
                child, namespace if name is None else f"{namespace}_{name}"
            )


def _check_server(
    context: IntegrationContext, server: FastMCP, *, feature: str, namespace: str
) -> None:
    name = f"mcp.dependencies:{feature}:{namespace}"
    if not isinstance(server, McpServer):
        context.record(CheckResult(name, "skipped"))
        return
    failed = False
    for component, dependencies in server.injections:
        for dependency in dependencies:
            if context.available(DependencyKey(dependency, ""), Scope.REQUEST):
                continue
            failed = True
            qualified = qualified_name(dependency)
            context.report(
                CheckIssue(
                    "canon.providers.E008",
                    f"MCP {component} in namespace {namespace!r} injects "
                    f"{qualified} without an APP/SESSION/REQUEST binding",
                    "Register the default-component service in a feature provider.",
                    feature_names=(feature,),
                    locations=(f"MCP {namespace} ({component})", qualified),
                )
            )
    context.record(CheckResult(name, "failed" if failed else "passed"))
