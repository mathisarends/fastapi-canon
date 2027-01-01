from __future__ import annotations

import inspect
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from fastapi import FastAPI

from fastapi_canon.composition import inspect_app
from fastapi_canon.composition.operations import (
    APPLICATION,
    declared_endpoint,
    http_routes,
    websocket_routes,
)
from fastapi_canon.composition.routes import unmet_prerequisites
from fastapi_canon.diagnostics import CheckIssue, CheckReport, CheckResult
from fastapi_canon.integrations.base import attached_route
from fastapi_canon.routing import inherited_namespace
from fastapi_canon.targets import relative_location

if TYPE_CHECKING:
    from fastapi_canon.checks import GatePolicy

_CHECK = "composition.gates"
_SETTING = "public-operations"
_ROUTER = "Add requires= to the operation or its router"
_MCP = "Add requires= to the operation, router or mount, or pass Mcp(auth=...)"


@dataclass(frozen=True, slots=True, kw_only=True)
class ServedOperation:
    name: str
    label: str
    feature: str
    protected: bool
    public: bool = False
    listable: bool = False
    repair: str = _ROUTER
    locations: tuple[str, ...] = ()

    @property
    def undeclared(self) -> bool:
        return not (self.protected or self.public)


def served_operations(app: FastAPI, *, root: Path) -> Iterator[ServedOperation]:
    description = inspect_app(app)
    locations = dict(_locations(app, root))
    endpoints = description.mcp_endpoints
    authenticated = bool(endpoints) and all(item.authenticated for item in endpoints)
    for endpoint in endpoints:
        for mount in endpoint.mounts:
            yield ServedOperation(
                name=f"mount:{mount.namespace}",
                label=f"MCP mount {mount.namespace!r}",
                feature=mount.feature_name,
                protected=endpoint.authenticated or bool(mount.gates),
                public=mount.public,
                repair=_MCP,
            )
    for feature in description.features:
        for operation in (*feature.operations, *feature.websocket_operations):
            name = operation.operation_id or ""
            methods = "|".join(operation.methods)
            yield ServedOperation(
                name=name,
                label=f"Operation {name!r} ({methods} {operation.path})",
                feature=feature.name,
                protected=bool(operation.gates),
                public=operation.public,
                listable=feature.name == APPLICATION,
                locations=locations.get(_Route(name, operation.path), ()),
            )
        for declared in feature.mcp_operations:
            yield ServedOperation(
                name=declared.name,
                label=f"MCP {declared.kind} {declared.name!r}",
                feature=feature.name,
                protected=authenticated or bool(declared.gates),
                public=declared.public,
                repair=_MCP,
            )


def check_gates(
    processes: Sequence[Sequence[ServedOperation]], policy: GatePolicy
) -> CheckReport:
    listed = policy.public_operations
    issues = (
        *chain.from_iterable(_undeclared(served, listed) for served in processes),
        *_stale(tuple(chain.from_iterable(processes)), listed),
    )
    return CheckReport(issues, (CheckResult(_CHECK, "failed" if issues else "passed"),))


def skipped_gates(report: CheckReport) -> CheckReport:
    failed = [check.name for check in report.checks if check.status == "failed"]
    reason = unmet_prerequisites(failed)
    return CheckReport((), (CheckResult(_CHECK, "skipped", reason),))


def _undeclared(
    served: Sequence[ServedOperation], listed: Sequence[str]
) -> Iterator[CheckIssue]:
    undeclared = [item for item in served if item.undeclared]
    matches = Counter(item.name for item in undeclared if item.listable)
    for item in undeclared:
        if not item.listable:
            hint = f"{item.repair}. Use requires=public to open it."
        elif item.name not in listed:
            hint = f"{item.repair}, or list {item.name!r} under {_SETTING}."
        elif matches[item.name] > 1:
            hint = (
                f"{item.name!r} under {_SETTING} matches {matches[item.name]} "
                "operations without a gate. Name them differently or add requires=."
            )
        else:
            continue
        yield CheckIssue(
            "canon.composition.E003",
            f"{item.label} has no gate",
            hint,
            feature_names=(item.feature,),
            locations=item.locations,
        )


def _stale(
    served: Sequence[ServedOperation], listed: Sequence[str]
) -> Iterator[CheckIssue]:
    for name in listed:
        named = [item for item in served if item.name == name]
        if any(item.undeclared and item.listable for item in named):
            continue
        if not named:
            yield CheckIssue(
                "canon.composition.E004",
                f"{_SETTING} lists {name!r}, which is not installed",
                f"Correct {name!r} or remove it from {_SETTING}.",
            )
            continue
        item = next((item for item in named if item.listable), named[0])
        if item.protected:
            reason = "is protected"
        elif item.public:
            reason = "declares requires=public"
        else:
            reason = "must declare access in code"
        yield CheckIssue(
            "canon.composition.E004",
            f"{_SETTING} lists {name!r}, but {item.label} {reason}",
            f"Remove {name!r} from {_SETTING}.",
            feature_names=(item.feature,),
            locations=item.locations,
        )


class _Route(NamedTuple):
    name: str
    path: str


def _locations(app: FastAPI, root: Path) -> Iterator[tuple[_Route, tuple[str, ...]]]:
    for route in http_routes(app.router):
        name = route.operation_id or route.unique_id
        yield _Route(name, route.path), _location(declared_endpoint(route), root)
    for path, socket in websocket_routes(app.router):
        endpoint = getattr(socket, "endpoint", None)
        if attached_route(endpoint) is None:
            namespace = inherited_namespace(endpoint)
            name = f"{namespace}.{socket.name}" if namespace else socket.name
            yield _Route(name, path), _location(endpoint, root)


def _location(endpoint: object, root: Path) -> tuple[str, ...]:
    function = inspect.unwrap(endpoint) if callable(endpoint) else endpoint
    code = getattr(function, "__code__", None)
    if code is None:
        return ()
    source = Path(code.co_filename)
    return (relative_location(source.resolve(), code.co_firstlineno, root),)
