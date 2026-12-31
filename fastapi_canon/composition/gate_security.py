import re
from collections.abc import Iterable, Iterator, Mapping
from itertools import chain, product
from typing import Any, NamedTuple, cast

from fastapi import FastAPI
from pydantic import JsonValue

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.routing import (
    AlternativeDependency,
    AuthenticationDependency,
    Bearer,
    CookieAuth,
    constituent_dependencies,
)
from fastapi_canon.routing.credentials import CredentialInput
from fastapi_canon.routing.references import FieldRef
from fastapi_canon.traversal import iter_contract_routes

type Choices = tuple[frozenset[str], ...]


class _Operation(NamedTuple):
    path: str
    method: str


class _Schemes:
    def __init__(self, names: Mapping[FieldRef, str] | None = None) -> None:
        self.names = names
        self.definitions: dict[str, dict[str, str]] = {}

    def register(self, credential: CredentialInput) -> str:
        marker = credential.marker
        if isinstance(marker, Bearer):
            key = marker.scheme_name or "HTTPBearer"
            scheme = {"type": "http", "scheme": "bearer"}
        else:
            field = credential.reference
            name = (
                marker.name
                if field is None
                else self._referenced_name(field, marker.scheme_name)
            )
            key = (
                marker.scheme_name or _default_name(name or "") or type(marker).__name__
            )
            location = "cookie" if isinstance(marker, CookieAuth) else "header"
            scheme = {"type": "apiKey", "in": location}
            if name is not None:
                scheme["name"] = name
        if marker.description is not None:
            scheme["description"] = marker.description
        _add_scheme(self.definitions, key, scheme)
        return key

    def _referenced_name(self, field: FieldRef, key: str | None) -> str | None:
        if self.names is not None:
            return self.names[field]
        assert key is not None
        return self.definitions.get(key, {}).get("name")


def _default_name(name: str) -> str:
    return "".join(
        word[0].upper() + word[1:] for word in re.findall(r"[a-zA-Z0-9]+", name)
    )


def _add_scheme(
    definitions: dict[str, dict[str, str]], key: str, scheme: dict[str, str]
) -> None:
    if definitions.setdefault(key, scheme) != scheme:
        raise FeatureConfigurationError(
            f"Conflicting OpenAPI security scheme {key!r}. "
            "Use distinct scheme_name values."
        )


def validate_gate_security(app: FastAPI, document: dict[str, Any]) -> None:
    schemes = _Schemes()
    schemes.definitions.update(
        document.get("components", {}).get("securitySchemes", {})
    )
    pending: list[CredentialInput] = []
    for _, route in _documented_routes(app):
        for step in constituent_dependencies(getattr(route, "dependencies", ())):
            if (
                not isinstance(step, AuthenticationDependency)
                or step.credential is None
            ):
                continue
            credential = step.credential
            if credential.reference is None:
                schemes.register(credential)
            elif credential.marker.scheme_name:
                pending.append(credential)
    for credential in pending:
        schemes.register(credential)


def _requirements(app: FastAPI, schemes: _Schemes) -> dict[_Operation, Choices]:
    requirements: dict[_Operation, Choices] = {}
    for path, route in _documented_routes(app):
        choices = _choices(getattr(route, "dependencies", ()), schemes)
        if "security" in (getattr(route, "openapi_extra", None) or {}):
            continue
        if any(choices):
            for method in route.methods:
                requirements[_Operation(path, method.lower())] = choices
    return requirements


def _documented_routes(app: FastAPI) -> Iterator[tuple[str, Any]]:
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        if getattr(route, "methods", None) and getattr(
            route, "include_in_schema", True
        ):
            yield path, route


def install_gate_security(app: FastAPI, names: Mapping[FieldRef, str]) -> None:
    schemes = _Schemes(names)
    requirements = _requirements(app, schemes)
    if not schemes.definitions:
        return
    previous = app.openapi
    compiled: object = None

    def openapi() -> dict[str, JsonValue]:
        nonlocal compiled
        document = previous()
        if document is not compiled:
            definitions = document.setdefault("components", {}).setdefault(
                "securitySchemes", {}
            )
            for key, scheme in schemes.definitions.items():
                _add_scheme(definitions, key, scheme.copy())
            for (path, method), choices in requirements.items():
                operation = document.get("paths", {}).get(path, {}).get(method)
                if operation:
                    operation["security"] = _security(
                        choices, operation.get("security", [])
                    )
            compiled = document
        return document

    cast(Any, app).openapi = openapi


def _choices(dependencies: Iterable[object], schemes: _Schemes) -> Choices:
    paths: Choices = (frozenset(),)
    for dependency in dependencies:
        match dependency:
            case AuthenticationDependency(credential=credential) if (
                credential is not None
            ):
                key = schemes.register(credential)
                paths = tuple(path.union((key,)) for path in paths)
            case AlternativeDependency(branches=branches):
                options = tuple(
                    chain.from_iterable(
                        _choices((item.step.dependency for item in branch), schemes)
                        for branch in branches
                    )
                )
                if options[0]:
                    options = tuple(option for option in options if option)
                paths = tuple(
                    dict.fromkeys(
                        path | option for path, option in product(paths, options)
                    )
                )
    return paths


def _security(
    choices: Choices, existing: list[dict[str, list[str]]]
) -> list[dict[str, list[str]]]:
    return [
        item | {name: [] for name in sorted(option)}
        for item, option in product(existing or [{}], choices)
    ]
