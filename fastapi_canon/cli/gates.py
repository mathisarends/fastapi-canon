from __future__ import annotations

import inspect
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from fastapi import FastAPI

from fastapi_canon.composition import inspect_app
from fastapi_canon.composition.operations import (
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

type _Setting = Literal["public-operations", "public-mcp-operations"]
type _Entry = tuple[_Setting, str]

_CHECK = "composition.gates"
_REPAIRS: dict[_Setting, str] = {
    "public-operations": "Add requires= to the operation or its router",
    "public-mcp-operations": (
        "Add requires= to the operation, router or mount, pass Mcp(auth=...)"
    ),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class ServedOperation:
    name: str
    label: str
    feature: str
    protected: bool
    setting: _Setting = "public-operations"
    locations: tuple[str, ...] = ()

    @property
    def entry(self) -> _Entry:
        return self.setting, self.name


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
                setting="public-mcp-operations",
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
                locations=locations.get(_Route(name, operation.path), ()),
            )
        for declared in feature.mcp_operations:
            yield ServedOperation(
                name=declared.name,
                label=f"MCP {declared.kind} {declared.name!r}",
                feature=feature.name,
                protected=authenticated or bool(declared.gates),
                setting="public-mcp-operations",
            )


def check_gates(
    processes: Sequence[Sequence[ServedOperation]], policy: GatePolicy
) -> CheckReport:
    listed: tuple[_Entry, ...] = (
        *(("public-operations", name) for name in policy.public_operations),
        *(("public-mcp-operations", name) for name in policy.public_mcp_operations),
    )
    issues = (
        *chain.from_iterable(_unprotected(served, listed) for served in processes),
        *_stale(tuple(chain.from_iterable(processes)), listed),
    )
    return CheckReport(issues, (CheckResult(_CHECK, "failed" if issues else "passed"),))


def skipped_gates(report: CheckReport) -> CheckReport:
    failed = [check.name for check in report.checks if check.status == "failed"]
    reason = unmet_prerequisites(failed)
    return CheckReport((), (CheckResult(_CHECK, "skipped", reason),))


def _unprotected(
    served: Sequence[ServedOperation], listed: Sequence[_Entry]
) -> Iterator[CheckIssue]:
    unprotected = [item for item in served if not item.protected]
    matches = Counter(item.entry for item in unprotected)
    for item in unprotected:
        if item.entry not in listed:
            hint = (
                f"{_REPAIRS[item.setting]}, or list {item.name!r} under {item.setting}."
            )
        elif matches[item.entry] > 1:
            hint = (
                f"{item.name!r} under {item.setting} matches {matches[item.entry]} "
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
    served: Sequence[ServedOperation], listed: Sequence[_Entry]
) -> Iterator[CheckIssue]:
    public = {item.entry for item in served if not item.protected}
    protected = {item.entry: item for item in served if item.protected}
    for entry in listed:
        if entry in public:
            continue
        setting, name = entry
        item = protected.get(entry)
        if item is None:
            yield CheckIssue(
                "canon.composition.E004",
                f"{setting} lists {name!r}, which is not installed",
                f"Correct {name!r} or remove it from {setting}.",
            )
            continue
        yield CheckIssue(
            "canon.composition.E004",
            f"{setting} lists {name!r}, but {item.label} is protected",
            f"Remove {name!r} from {setting}.",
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
