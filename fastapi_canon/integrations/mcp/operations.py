from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter
from fastmcp import FastMCP

from fastapi_canon.diagnostics import ErrorInfo, McpKind, McpOperationInfo
from fastapi_canon.error import AnyError
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import IntegrationContext, IntegrationError
from fastapi_canon.routing import (
    HttpRouter,
    McpGroup,
    McpOperation,
    access_steps,
    gate_errors,
    gate_names,
    gate_steps,
    is_public,
    mcp_groups,
)

from .components import MountGate, OperationServer, operation_handler
from .options import McpOptions
from .tool_errors import ArgumentFailures

DUPLICATE_NAME = "canon.mcp.E004"
DUPLICATE_NAME_HINT = (
    "Set a distinct operation name, Router(namespace=) or McpMount(namespace=)."
)


@dataclass(frozen=True, slots=True)
class OperationSource:
    feature: str
    server: FastMCP
    namespace: str | None
    declaration: str
    operations: tuple[McpOperationInfo, ...] = ()
    gate: MountGate | None = None
    public: bool = False


def mounted_sources(context: IntegrationContext) -> tuple[OperationSource, ...]:
    sources = []
    for feature, mount in context.parts:
        declaration = f"McpMount(namespace={mount.namespace!r})"
        declared = gate_steps(mount.requires)
        steps = access_steps(declared, context.application_steps, operation=declaration)
        gate = MountGate(mount.server, steps, declaration) if steps else None
        sources.append(
            OperationSource(
                feature,
                mount.server,
                mount.namespace,
                declaration,
                gate=gate,
                public=is_public(step.dependency for step in declared),
            )
        )
    return tuple(sources)


def router_sources(
    context: IntegrationContext, options: McpOptions
) -> tuple[OperationSource, ...]:
    owners = {id(router): feature for feature, router in context.feature_routers}
    sources: list[OperationSource] = []
    for group in mcp_groups(context.routers):
        feature = next(
            (owners[id(router)] for router in group.ancestors if id(router) in owners),
            "<application>",
        )
        namespace = (
            None if group.namespace is None else group.namespace.replace(".", "_")
        )
        server = OperationServer(
            group.namespace or feature,
            mask_error_details=options.mask_error_details,
            middleware=[ArgumentFailures()],
            session_state_store=options.session_state_store,
            on_duplicate="error",
        )
        declaration = f"Router(namespace={group.namespace!r})"
        declared: set[tuple[McpKind, str]] = set()
        for operation in group.operations:
            key = (operation.kind, operation.name)
            if key in declared:
                raise IntegrationError(
                    DUPLICATE_NAME,
                    f"Duplicate {operation.label} on {declaration}",
                    DUPLICATE_NAME_HINT,
                )
            declared.add(key)
            _register(server, group, operation)
        described = tuple(
            McpOperationInfo(
                feature,
                operation.kind,
                exposed_name(operation.name, namespace)
                if operation.uri is None
                else exposed_uri(operation.uri, namespace),
                gates=gate_names(group.dependencies(operation)),
                errors=_described_errors(group, operation, context.root_router),
                public=group.public(operation),
            )
            for operation in group.operations
        )
        sources.append(
            OperationSource(feature, server, namespace, declaration, described)
        )
    return tuple(sources)


def exposed_name(name: str, namespace: str | None) -> str:
    return name if namespace is None else f"{namespace}_{name}"


def exposed_uri(uri: str, namespace: str | None) -> str:
    scheme, separator, path = uri.partition("://")
    if namespace is None or not separator:
        return uri
    return f"{scheme}{separator}{namespace}/{path}"


def _register(
    server: OperationServer, group: McpGroup, operation: McpOperation
) -> None:
    steps = group.steps(operation)
    options: dict[str, Any] = dict(operation.options)
    if steps and _runs_in_background(options.get("task")):
        raise FeatureConfigurationError(
            f"{operation.label} runs in the background, after the request that "
            "its gates check. Declare it on a router without requires=."
        )
    if "timeout_seconds" in options:
        options["timeout"] = options.pop("timeout_seconds")
    handler = operation_handler(
        operation.function,
        _errors(group, operation),
        gates=steps,
        kind=operation.kind,
        operation=operation.label,
    )
    try:
        match operation.kind:
            case "tool":
                FastMCP.tool(server, handler, name=operation.name, **options)
            case "prompt":
                FastMCP.prompt(server, handler, name=operation.name, **options)
            case _:
                FastMCP.resource(server, operation.name, **options)(handler)
    except (TypeError, ValueError) as error:
        raise FeatureConfigurationError(
            f"{operation.label} cannot be declared: {error}"
        ) from error


def _errors(group: McpGroup, operation: McpOperation) -> Sequence[AnyError]:
    errors: dict[type[Exception], AnyError] = {}
    inherited = (*gate_errors(operation.gates), *reversed(group.raises))
    for error in (*operation.raises, *group.route_errors(operation), *inherited):
        errors.setdefault(error.error, error)
    return tuple(errors.values())


def _described_errors(
    group: McpGroup, operation: McpOperation, root: APIRouter | None
) -> tuple[ErrorInfo, ...]:
    return tuple(
        ErrorInfo(
            error.code,
            error.type,
            error.status,
            _error_origin(error, group, operation, root=root),
            error.title,
        )
        for error in _errors(group, operation)
    )


def _error_origin(
    error: AnyError,
    group: McpGroup,
    operation: McpOperation,
    *,
    root: APIRouter | None,
) -> str:
    if error in operation.raises:
        return "operation"
    if error in group.route_errors(operation):
        return "route"
    if error in gate_errors(operation.gates):
        return "operation.requires"
    for router in reversed(group.ancestors):
        if not isinstance(router, HttpRouter) or error not in router.raises:
            continue
        if router is root:
            return "composition.router_factory"
        return "router.requires" if error in router.gate_errors else "router"
    return "router"


def _runs_in_background(task: object) -> bool:
    if task is None or isinstance(task, bool):
        return bool(task)
    supports_tasks = getattr(task, "supports_tasks", None)
    return supports_tasks is None or bool(supports_tasks())
