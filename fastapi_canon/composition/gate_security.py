from collections.abc import Iterable
from itertools import chain, product
from typing import Any, NamedTuple, cast

from fastapi import FastAPI
from pydantic import JsonValue

from fastapi_canon.routing import AlternativeDependency, AuthenticationDependency
from fastapi_canon.traversal import iter_contract_routes

type Schemes = frozenset[str]
type Choices = tuple[Schemes, ...]


class _Operation(NamedTuple):
    path: str
    method: str


def install_gate_security(app: FastAPI) -> None:
    requirements: dict[_Operation, Choices] = {}
    for path, route in iter_contract_routes(app.routes, include_mounts=False):
        if "security" in (getattr(route, "openapi_extra", None) or {}):
            continue
        choices = _choices(getattr(route, "dependencies", ()))
        if any(choices):
            for method in getattr(route, "methods", None) or ():
                requirements[_Operation(path, method.lower())] = choices
    if not requirements:
        return
    previous = app.openapi
    compiled: object = None

    def openapi() -> dict[str, JsonValue]:
        nonlocal compiled
        document = previous()
        if document is not compiled:
            for (path, method), choices in requirements.items():
                operation = document.get("paths", {}).get(path, {}).get(method)
                if operation and "security" in operation:
                    operation["security"] = _security(choices, operation["security"])
            compiled = document
        return document

    cast(Any, app).openapi = openapi


def _choices(dependencies: Iterable[object]) -> Choices:
    paths: Choices = (frozenset(),)
    for dependency in dependencies:
        match dependency:
            case AuthenticationDependency(credential=credential) if (
                credential is not None
            ):
                paths = tuple(path.union((credential.scheme_name,)) for path in paths)
            case AlternativeDependency(branches=branches):
                options = tuple(
                    chain.from_iterable(
                        _choices(item.step.dependency for item in branch)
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
    owned = frozenset(chain.from_iterable(choices))
    other = [item for item in existing if owned.isdisjoint(item)]
    return [
        item | {name: [] for name in sorted(option)}
        for item, option in product(other or [{}], choices)
    ]
