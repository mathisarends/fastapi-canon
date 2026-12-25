from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastmcp import FastMCP

from fastapi_canon.error import AnyError
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import IntegrationContext, IntegrationError
from fastapi_canon.routing import (
    McpGroup,
    McpKind,
    McpOperation,
    gate_errors,
    mcp_groups,
)

from .options import McpOptions
from .server import OperationServer, operation_handler

DUPLICATE_NAME = "canon.mcp.E004"
DUPLICATE_NAME_HINT = (
    "Set a distinct operation name, Router(namespace=) or McpMount(namespace=)."
)


@dataclass(frozen=True, slots=True)
class DeclaredMount:
    feature: str
    server: FastMCP
    namespace: str | None
    declaration: str


def declared_mounts(context: IntegrationContext) -> tuple[DeclaredMount, ...]:
    return tuple(
        DeclaredMount(
            feature,
            mount.server,
            mount.namespace,
            f"McpMount(namespace={mount.namespace!r})",
        )
        for feature, mount in context.parts
    )


def router_mounts(
    context: IntegrationContext, options: McpOptions
) -> tuple[DeclaredMount, ...]:
    owners = {id(router): feature for feature, router in context.feature_routers}
    mounts: list[DeclaredMount] = []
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
        mounts.append(DeclaredMount(feature, server, namespace, declaration))
    return tuple(mounts)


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
    for error in (*operation.raises, *inherited):
        errors.setdefault(error.exception, error)
    return tuple(errors.values())


def _runs_in_background(task: object) -> bool:
    if task is None or isinstance(task, bool):
        return bool(task)
    supports_tasks = getattr(task, "supports_tasks", None)
    return supports_tasks is None or bool(supports_tasks())
