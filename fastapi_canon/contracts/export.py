from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from types import MappingProxyType
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI
from fastapi.routing import APIRoute

from fastapi_canon.composition import Bundle, Feature
from fastapi_canon.composition.bundle import select_bundles
from fastapi_canon.composition.installation import installed_contract_routes
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integration import (
    ContractExporter,
    FeatureContractExporter,
    attached_route,
)
from fastapi_canon.openapi import export_openapi
from fastapi_canon.traversal import iter_contract_routes

OPENAPI = "openapi"


@dataclass(frozen=True, slots=True)
class ContractSelection:
    features: tuple[Feature, ...] | None = None
    paths: tuple[str, ...] | None = None
    bundles: tuple[Bundle | str, ...] | None = None

    def __post_init__(self) -> None:
        if self.features is None and self.paths is None and self.bundles is None:
            raise ConfigurationError(
                "ContractSelection needs features, bundles or paths"
            )
        object.__setattr__(self, "bundles", _bundle_selection(self.bundles))
        object.__setattr__(self, "features", _feature_selection(self.features))
        object.__setattr__(self, "paths", _path_selection(self.paths))


@dataclass(frozen=True, slots=True)
class Contracts:
    # smelt: ignore-next[typing/untyped-dict-field] -- public contract documents
    documents: Mapping[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "documents", MappingProxyType(dict(self.documents)))

    @property
    # smelt: ignore-next[typing/untyped-dict-return] -- public OpenAPI document
    def openapi(self) -> dict[str, Any] | None:
        return self.documents.get(OPENAPI)

    @property
    # smelt: ignore-next[typing/untyped-dict-return] -- public OpenRPC document
    def openrpc(self) -> dict[str, Any] | None:
        return self.documents.get("openrpc")


def export_contracts(
    app: FastAPI,
    *,
    kinds: Sequence[str] | None = None,
    selection: ContractSelection | None = None,
    base_url: str = "{baseUrl}",
) -> Contracts:
    if not isinstance(app, FastAPI):
        raise TypeError("export_contracts requires a FastAPI application")
    selected = None if kinds is None else tuple(kinds)
    if selected is not None and (
        not selected
        or len(set(selected)) != len(selected)
        or any(not isinstance(kind, str) or not kind for kind in selected)
    ):
        raise ConfigurationError(
            "kinds must contain unique, nonempty contract kind names"
        )
    if selection is not None and not isinstance(selection, ContractSelection):
        raise TypeError("selection must be a ContractSelection")
    routes, features = (
        _select_routes(app, selected, selection)
        if selection is not None
        else (None, None)
    )
    candidates = tuple(iter_contract_routes(app.routes)) if routes is None else routes
    documents: dict[str, dict[str, Any]] = {}
    if selected is None or OPENAPI in selected:
        documents[OPENAPI] = export_openapi(
            app, None if routes is None else partial(_select_openapi, routes=routes)
        )
    for kind, exporter in route_exporters(candidates).items():
        if selected is not None and kind not in selected:
            continue
        owned = tuple(
            (path, route) for path, route in candidates if _exporter_kind(route) == kind
        )
        exported = (
            exporter.export_features(app, owned, base_url=base_url, features=features)
            if features is not None and isinstance(exporter, FeatureContractExporter)
            else exporter.export(app, owned, base_url=base_url)
        )
        if exported is not None:
            documents[kind] = exported
    return Contracts(documents)


def route_exporters(
    routes: Sequence[tuple[str, Any]],
) -> dict[str, ContractExporter]:
    exporters: dict[str, ContractExporter] = {}
    for _, route in routes:
        exporter = _exporter(route)
        if exporter is None:
            continue
        previous = exporters.setdefault(exporter.kind, exporter)
        if previous is not exporter and type(previous) is not type(exporter):
            raise ConfigurationError(
                f"Contract kind {exporter.kind!r} is exported by both "
                f"{type(previous).__name__} and {type(exporter).__name__}"
            )
        if exporter.kind == OPENAPI:
            raise ConfigurationError(
                "Contract kind 'openapi' is reserved for HTTP routes"
            )
    return exporters


def _bundle_selection(
    values: Sequence[Bundle | str] | None,
) -> tuple[Bundle | str, ...] | None:
    if values is None:
        return None
    raw: object = values
    if isinstance(raw, (Bundle, str)):
        raise TypeError("bundles must be a tuple of Bundle objects or names")
    bundles = tuple(values)
    if not all(isinstance(item, (Bundle, str)) for item in bundles):
        raise TypeError("bundles must contain Bundle objects or names")
    if not bundles or len(set(bundles)) != len(bundles):
        raise ConfigurationError("bundles must contain unique Bundle objects or names")
    return bundles


def _feature_selection(values: Sequence[Feature] | None) -> tuple[Feature, ...] | None:
    if values is None:
        return None
    if isinstance(values, Feature):
        raise TypeError("features must be a tuple of Feature objects, not one")
    features = tuple(values)
    if any(not isinstance(feature, Feature) for feature in features):
        raise TypeError("features must contain Feature objects, not names")
    if not features or len({id(feature) for feature in features}) != len(features):
        raise ConfigurationError("features must contain unique Feature objects")
    return features


def _path_selection(values: Sequence[str] | None) -> tuple[str, ...] | None:
    if values is None:
        return None
    if isinstance(values, str):
        raise TypeError("paths must be a tuple of path templates, not a string")
    paths = tuple(values)
    if any(not isinstance(path, str) or not path.startswith("/") for path in paths):
        raise ConfigurationError(
            "paths must contain absolute registered path templates"
        )
    if not paths or len(set(paths)) != len(paths):
        raise ConfigurationError("paths must contain unique registered path templates")
    return paths


def _select_routes(
    app: FastAPI, kinds: tuple[str, ...] | None, selection: ContractSelection
) -> tuple[tuple[tuple[str, Any], ...], frozenset[str] | None]:
    installed = installed_contract_routes(app)
    bundles = select_bundles(installed.bundles, selection.bundles or ())
    requested = {id(feature) for feature in selection.features or ()}
    foreign = [
        feature.name
        for feature in selection.features or ()
        if not any(feature is candidate for candidate in installed.features)
    ]
    if foreign:
        raise ConfigurationError(
            "Feature objects are not installed in this application: "
            + ", ".join(foreign)
            + "; use the exact Feature instances passed to Composition"
        )
    owned = [
        entry
        for entry in installed.routes
        if id(entry.feature) in requested or entry.bundle in bundles
    ]
    owned_keys = {(entry.path, id(entry.route)) for entry in owned}
    features = (
        frozenset(entry.feature.name for entry in owned)
        if requested or bundles
        else None
    )
    root_http = {
        _route_key(path, route)
        for path, route in iter_contract_routes(app.routes, include_mounts=False)
        if isinstance(getattr(route, "original_route", route), APIRoute)
        and route.include_in_schema
    }
    include_http = kinds is None or OPENAPI in kinds
    eligible = []
    for path, route in iter_contract_routes(app.routes):
        kind = _exporter_kind(route)
        selected_http = include_http and _route_key(path, route) in root_http
        selected_integration = kind is not None and (kinds is None or kind in kinds)
        if selected_http or selected_integration:
            eligible.append((path, route))
    missing = set(selection.paths or ()) - {path for path, _ in eligible}
    if missing:
        raise ConfigurationError(
            "No registered routes for selected contract kinds at: "
            + ", ".join(sorted(missing))
            + "; mounted HTTP applications keep separate OpenAPI documents"
        )
    chosen = tuple(
        (path, route)
        for path, route in eligible
        if (not (requested or bundles) or _route_key(path, route) in owned_keys)
        and (selection.paths is None or path in selection.paths)
    )
    if not chosen:
        raise ConfigurationError(
            "Contract selection matches no documented registered routes"
        )
    return chosen, features


def _route_key(path: str, route: Any) -> tuple[str, int]:
    return path, id(getattr(route, "original_route", route))


def _select_openapi(
    document: dict[str, Any], routes: tuple[tuple[str, Any], ...]
) -> None:
    methods: dict[str, set[str]] = {}
    for path, route in routes:
        if isinstance(getattr(route, "original_route", route), APIRoute):
            methods.setdefault(path, set()).update(
                method.lower() for method in route.methods
            )
    http_methods = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    document["paths"] = {
        path: {
            name: value
            for name, value in item.items()
            if name not in http_methods or name in methods[path]
        }
        for path, item in document.get("paths", {}).items()
        if path in methods and any(method in item for method in methods[path])
    }
    retain_referenced_schemas(document)
    used_tags: set[str] = set()
    for item in document["paths"].values():
        for name, operation in item.items():
            if name in http_methods:
                used_tags.update(operation.get("tags", ()))
    if "tags" in document:
        tags = [tag for tag in document["tags"] if tag.get("name") in used_tags]
        if tags:
            document["tags"] = tags
        else:
            del document["tags"]


def retain_referenced_schemas(document: dict[str, Any]) -> None:
    components = document.get("components", {})
    schemas = components.pop("schemas", {})
    reachable: dict[str, Any] = {}
    prefix = "#/components/schemas/"
    pending: list[Any] = [document]
    while pending:
        value = pending.pop()
        match value:
            case dict():
                pending.extend(value.values())
            case list():
                pending.extend(value)
            case str() if value.startswith(prefix):
                name = (
                    unquote(value[len(prefix) :].split("/")[0])
                    .replace("~1", "/")
                    .replace("~0", "~")
                )
                if name in schemas and name not in reachable:
                    reachable[name] = schemas[name]
                    pending.append(schemas[name])
    if reachable:
        components["schemas"] = dict(sorted(reachable.items()))
    elif "components" in document and not components:
        del document["components"]


def _exporter_kind(route: object) -> str | None:
    exporter = _exporter(route)
    return exporter.kind if exporter is not None else None


def _exporter(route: object) -> ContractExporter | None:
    attached = attached_route(getattr(route, "endpoint", None))
    return attached.contract if attached is not None else None
