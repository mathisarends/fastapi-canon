from __future__ import annotations

import sys
from collections.abc import Iterator
from inspect import iscoroutinefunction
from pathlib import Path
from types import FunctionType
from typing import TYPE_CHECKING, Any

from fastapi_canon.integration import Parts

if TYPE_CHECKING:
    from dishka import Provider

type DeclaredPorts = frozenset[tuple[str, type[Any]]]

_INSTALLED = frozenset({"site-packages", "dist-packages"})


def undeclared_ports(
    providers: Parts[Provider], declared: DeclaredPorts
) -> Iterator[tuple[str, type[Any]]]:
    covered = declared.union(_alias_sources(providers, declared))
    packages = frozenset(_application_packages(providers, declared))
    for feature, provider in providers:
        for factory in provider.factories:
            port = factory.provides.type_hint
            if (
                isinstance(port, type)
                and (provider.component or "", port) not in covered
                and _belongs_to_application(port, packages)
                and _has_async_methods(port)
            ):
                yield feature, port


def _alias_sources(
    providers: Parts[Provider], declared: DeclaredPorts
) -> Iterator[tuple[str, type[Any]]]:
    for _, provider in providers:
        component = provider.component or ""
        for alias in provider.aliases:
            if (component, alias.provides.type_hint) in declared:
                yield component, alias.source.type_hint


def _application_packages(
    providers: Parts[Provider], declared: DeclaredPorts
) -> Iterator[str]:
    for _, port in declared:
        yield _package(port.__module__)
    for _, provider in providers:
        yield _package(type(provider).__module__)
        for factory in provider.factories:
            if not isinstance(factory.source, type):
                yield _package(getattr(factory.source, "__module__", None) or "")


def _belongs_to_application(port: type[Any], packages: frozenset[str]) -> bool:
    package = _package(port.__module__)
    if package in sys.stdlib_module_names:
        return False
    location = getattr(sys.modules.get(port.__module__), "__file__", None)
    return (
        package in packages
        or location is None
        or _INSTALLED.isdisjoint(Path(location).parts)
    )


def _has_async_methods(port: type[Any]) -> bool:
    members: dict[str, object] = {}
    for cls in reversed(port.__mro__):
        members.update(vars(cls))
    return any(
        _is_async(member)
        for name, member in members.items()
        if name == "__call__" or not name.startswith("_")
    )


def _is_async(member: object) -> bool:
    if type(member) is staticmethod or type(member) is classmethod:
        return iscoroutinefunction(member.__func__)
    return type(member) is FunctionType and iscoroutinefunction(member)


def _package(module: str) -> str:
    return module.partition(".")[0]
