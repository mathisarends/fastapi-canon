from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from inspect import iscoroutine
from typing import TYPE_CHECKING, NamedTuple

from fastapi import APIRouter, FastAPI
from starlette.routing import Route, WebSocketRoute, compile_path

from fastapi_canon.diagnostics import (
    CheckContext,
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    McpEndpointInfo,
    McpOperationInfo,
    OperationInfo,
    qualified_name,
)
from fastapi_canon.error import ErrorCatalog
from fastapi_canon.errors import ErrorConfigurationError, FeatureConfigurationError
from fastapi_canon.traversal import iter_contract_mounts, iter_contract_routes

from .configuration import CompositionConfig, composition_routers, owned_routers
from .introspection import FeatureSource, describe_composition, operation_headers
from .providers import reject_duplicate_contributions
from .responses import raw_get_response_issues

if TYPE_CHECKING:
    from fastapi_canon.error.types import JsonValue

    from .feature import Feature


def prepare_feature_routers(
    app: FastAPI, composition: CompositionConfig
) -> tuple[APIRouter, ...]:
    reject_duplicate_contributions(composition.all_features, "routers", "router")
    return prepare_routers(
        composition_routers(composition),
        composition.router_factory,
        lambda prefix: validate_websocket_paths(app, composition, prefix),
    )


def prepare_routers(
    routers: tuple[APIRouter, ...],
    router_factory: Callable[[], APIRouter] | None,
    validate_paths: Callable[[str], None],
) -> tuple[APIRouter, ...]:
    if router_factory is None:
        validate_paths("")
        return routers
    try:
        wrapper: object = router_factory()
    except Exception as error:
        msg = "router_factory failed"
        raise FeatureConfigurationError(msg) from error
    if not isinstance(wrapper, APIRouter):
        msg = f"router_factory returned {type(wrapper).__name__}, expected APIRouter"
        raise FeatureConfigurationError(msg)
    if wrapper.routes:
        msg = "router_factory must return a fresh APIRouter without routes"
        raise FeatureConfigurationError(msg)
    validate_paths(wrapper.prefix)
    try:
        for router in routers:
            wrapper.include_router(router)
    except Exception as error:
        msg = f"composition router failed to include feature routers: {error}"
        raise FeatureConfigurationError(msg) from error
    return (wrapper,)


def validate_websocket_paths(
    app: FastAPI, composition: CompositionConfig, prefix: str
) -> None:
    sources = [("<application>", "", app.router)]
    sources.extend(
        (feature.name, app.router.prefix + prefix, router)
        for feature, router in owned_routers(composition)
    )
    seen: dict[str, _WebSocketClaim] = {}
    for owner, shared_prefix, router in sources:
        for path, route in iter_contract_routes(router.routes, include_mounts=False):
            if not isinstance(getattr(route, "original_route", route), WebSocketRoute):
                continue
            path = shared_prefix + path
            pattern = compile_path(shared_prefix + route.path)[0].pattern
            key = re.sub(r"\(\?P<[^>]+>", "(?:", pattern)
            name = route.name
            location = f"WEBSOCKET {path} ({name})"
            previous = seen.get(key)
            if previous is not None:
                raise WebSocketPathError(
                    CheckIssue(
                        "canon.routing.E004",
                        f"Duplicate WebSocket path {path!r}: {previous.owner!r} "
                        f"({previous.name}) and {owner!r} ({name})",
                        "Use distinct effective WebSocket paths or remove the duplicate contribution.",
                        feature_names=tuple(dict.fromkeys((previous.owner, owner))),
                        locations=(previous.location, location),
                    )
                )
            seen[key] = _WebSocketClaim(owner, location, name)


def check_installed(
    app: FastAPI,
    description: CompositionInfo | None,
    features: tuple[Feature, ...],
    *,
    exclude_success: Sequence[str] = (),
) -> CheckReport:
    if description is None:
        raise FeatureConfigurationError("Composition description is unavailable")
    issues: list[CheckIssue] = []
    checks: list[CheckResult] = []
    check_operations(
        operation_headers(app.router, description.operations), issues, checks
    )
    check_http_paths(
        app.router, None, (), known=description.operations, issues=issues, checks=checks
    )
    issues.extend(_unmatched_exclusions(app.router, exclude_success))
    if any(
        check.name in {"http.operation_ids", "http.paths"} and check.status == "failed"
        for check in checks
    ):
        checks.append(CheckResult("http.contracts", "skipped"))
    else:
        cached = app.openapi_schema
        try:
            document = app.openapi()
        except ErrorConfigurationError as error:
            issues.append(
                CheckIssue(
                    "canon.contracts.E001",
                    str(error),
                    "Match route response contracts to the composed error catalog.",
                )
            )
            checks.append(CheckResult("http.contracts", "failed"))
        else:
            issues.extend(raw_get_response_issues(app, document))
            checks.append(CheckResult("http.contracts", "passed"))
        finally:
            app.openapi_schema = cached
    run_feature_checks(features, description, issues, checks=checks)
    return CheckReport(tuple(issues), tuple(checks))


def describe_features(
    app: FastAPI,
    composition: CompositionConfig,
    *,
    validation_router: APIRouter,
    registry: ErrorCatalog | None,
    uninstrumented_ports: Mapping[str, tuple[str, ...]] | None,
    mcp_endpoints: tuple[McpEndpointInfo, ...] = (),
    mcp_operations: tuple[McpOperationInfo, ...] = (),
) -> CompositionInfo:
    return describe_composition(
        tuple(
            FeatureSource(
                f.name,
                f.all_routers,
                tuple(qualified_name(p) for p in f.providers),
                None
                if uninstrumented_ports is None
                else uninstrumented_ports.get(f.name, ()),
            )
            for f in composition.all_features
        ),
        validation_router,
        registry,
        application_router=app.router,
        service=composition.service,
        mcp_endpoints=mcp_endpoints,
        mcp_operations=mcp_operations,
        shared_websocket=(
            None
            if composition.shared_websocket is None
            else composition.shared_websocket.router
        ),
    )


def check_operation_ids(
    app: FastAPI,
    description: CompositionInfo,
    *,
    issues: list[CheckIssue],
    checks: list[CheckResult],
) -> None:
    check_operations(
        (*operation_headers(app.router), *description.operations), issues, checks
    )


def validated_schema(
    document: Mapping[str, JsonValue], router: APIRouter
) -> ValidatedSchema:
    return ValidatedSchema(document, operation_headers(router))


def check_operations(
    operations: tuple[OperationInfo, ...],
    issues: list[CheckIssue],
    checks: list[CheckResult],
) -> None:
    seen: dict[str, tuple[OperationInfo, str]] = {}
    failed = False
    for operation in operations:
        operation_id = operation.operation_id
        if not operation.include_in_schema or operation_id is None:
            continue
        for method in operation.methods:
            previous = seen.get(operation_id)
            if previous is not None:
                failed = True
                issues.append(
                    CheckIssue(
                        "canon.routing.E002",
                        f"Duplicate operation ID {operation_id!r}",
                        "Set distinct operation_id values on these operations.",
                        feature_names=tuple(
                            dict.fromkeys(
                                (previous[0].feature_name, operation.feature_name)
                            )
                        ),
                        locations=(
                            f"{previous[1]} {previous[0].path}",
                            f"{method} {operation.path}",
                        ),
                    )
                )
            seen[operation_id] = (operation, method)
    checks.append(CheckResult("http.operation_ids", "failed" if failed else "passed"))


def check_http_paths(
    application: APIRouter,
    prepared_router: APIRouter | None,
    features: tuple[Feature, ...],
    *,
    known: tuple[OperationInfo, ...],
    issues: list[CheckIssue],
    checks: list[CheckResult],
) -> None:
    entries = [
        ("<application>", path, route)
        for path, route in iter_contract_routes(
            application.routes, include_mounts=False
        )
        if isinstance(getattr(route, "original_route", route), Route)
    ]
    if prepared_router is not None:
        owners: list[str] = []
        for feature in features:
            for router in feature.routers:
                owners.extend(
                    feature.name
                    for _, route in iter_contract_routes(
                        router.routes, include_mounts=False
                    )
                    if isinstance(getattr(route, "original_route", route), Route)
                )
        effective = [
            (path, route)
            for path, route in iter_contract_routes(
                prepared_router.routes, include_mounts=False
            )
            if isinstance(getattr(route, "original_route", route), Route)
        ]
        entries.extend(
            (owner, path, route)
            for owner, (path, route) in zip(owners, effective, strict=True)
        )
    installed = {
        (op.operation_id, op.path, op.methods): op.feature_name for op in known
    }
    seen: dict[_HttpDispatch, _HttpClaim] = {}
    failed = False
    for owner, path, route in entries:
        methods = tuple(sorted(route.methods or ()))
        identity = getattr(route, "operation_id", None) or getattr(
            route, "unique_id", None
        )
        owner = installed.get((identity, path, methods), owner)
        path_regex = route.path_regex or compile_path(route.path)[0]
        pattern = re.sub(r"\(\?P<[^>]+>", "(?:", path_regex.pattern)
        for method in methods:
            key = _HttpDispatch(method, pattern)
            previous = seen.get(key)
            if previous is not None:
                failed = True
                issues.append(
                    CheckIssue(
                        "canon.routing.E003",
                        f"Ambiguous HTTP route {method} {path}",
                        "Use distinct effective paths or HTTP methods; operation IDs do not change dispatch.",
                        feature_names=tuple(dict.fromkeys((previous.owner, owner))),
                        locations=(f"{method} {previous.path}", f"{method} {path}"),
                    )
                )
            else:
                seen[key] = _HttpClaim(owner, path)
    checks.append(CheckResult("http.paths", "failed" if failed else "passed"))


def run_feature_checks(
    features: tuple[Feature, ...],
    description: CompositionInfo,
    issues: list[CheckIssue],
    *,
    checks: list[CheckResult],
) -> None:
    for feature, info in zip(features, description.features, strict=True):
        for check in feature.checks:
            name = f"{feature.name}:{qualified_name(check)}"
            try:
                result: object = check(CheckContext(description, info))
                if iscoroutine(result):
                    result.close()
                    raise TypeError("checks must be synchronous")
                if not isinstance(result, (list, tuple)) or not all(
                    isinstance(issue, CheckIssue) for issue in result
                ):
                    raise TypeError("checks must return CheckIssue objects")
                findings: tuple[CheckIssue, ...] = tuple(result)
            except Exception:  # noqa: BLE001 -- one failing user check must not hide the remaining diagnostics
                issues.append(
                    CheckIssue(
                        "canon.checks.E001",
                        f"Feature check {name!r} did not complete",
                        "Fix the check function; it must return a finite sequence of CheckIssue objects.",
                        feature_names=(feature.name,),
                    )
                )
                checks.append(CheckResult(name, "incomplete"))
                continue
            issues.extend(
                replace(issue, feature_names=issue.feature_names or (feature.name,))
                for issue in findings
            )
            checks.append(
                CheckResult(
                    name,
                    "failed"
                    if any(issue.severity == "error" for issue in findings)
                    else "passed",
                )
            )


@dataclass(frozen=True, slots=True)
class ValidatedSchema:
    document: Mapping[str, JsonValue]
    operations: tuple[OperationInfo, ...]

    def matches(self, app: FastAPI) -> bool:
        return self.operations == operation_headers(app.router)


class WebSocketPathError(FeatureConfigurationError):
    def __init__(self, issue: CheckIssue) -> None:
        super().__init__(issue.message)
        self.issue = issue


class _WebSocketClaim(NamedTuple):
    owner: str
    location: str
    name: str


class _HttpDispatch(NamedTuple):
    method: str
    pattern: str


class _HttpClaim(NamedTuple):
    owner: str
    path: str


def _unmatched_exclusions(
    router: APIRouter, exclude_success: Sequence[str]
) -> Iterator[CheckIssue]:
    templates = {path for path, _ in iter_contract_routes(router.routes)}
    mounts = [path for path, _ in iter_contract_mounts(router.routes)]
    for entry in exclude_success:
        if entry in templates or any(
            entry == mount or entry.startswith(f"{mount}/") for mount in mounts
        ):
            continue
        yield CheckIssue(
            "canon.logging.W001",
            f"exclude_success entry {entry!r} matches no installed route",
            "Use the full route template, including the Composition prefix.",
            severity="warning",
            locations=(entry,),
        )
