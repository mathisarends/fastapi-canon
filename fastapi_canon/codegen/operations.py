import re
from collections.abc import Mapping
from typing import Any

from pydantic import JsonValue

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.sse.codegen import resolve_ref

from .errors import ClientNameError, UnsupportedContractError


class SdkOperations:
    def __init__(self, aliases: Any) -> None:
        if not isinstance(aliases, dict):
            raise ConfigurationError(
                "operation-names must map contract IDs to dotted client names"
            )
        self._aliases: Mapping[str, str] = aliases
        self._routes: dict[str, str] = {}
        self._members: dict[str, str] = {}
        self._namespaces: dict[str, str] = {}
        self.entries: dict[str, dict[str, str]] = {}

    def select(
        self, document: dict[str, Any], *, tags: Any, operations: tuple[str, ...] | None
    ) -> dict[str, JsonValue]:
        if not re.fullmatch(
            r"3\.[012]\.\d+(?:[-+].+)?", str(document.get("openapi", ""))
        ):
            raise UnsupportedContractError(
                "The app SDK requires OpenAPI 3.0, 3.1 or 3.2"
            )
        if tags is not None and (
            not isinstance(tags, list)
            or not tags
            or any(not isinstance(tag, str) or not tag for tag in tags)
            or len(set(tags)) != len(tags)
        ):
            raise ConfigurationError(
                "include-tags must contain unique nonempty OpenAPI tags"
            )
        wanted = set(tags) if tags is not None else set()
        selected = set(operations) if operations is not None else set()
        remaining = selected.copy()
        found: set[str] = set()
        paths = {}
        for path, raw in document.get("paths", {}).items():
            item = {}
            for key, op in resolve_ref(document, raw).items():
                if isinstance(op, dict) and "responses" in op:
                    matching = (
                        wanted.intersection(op.get("tags", [])) if wanted else set()
                    )
                    if wanted and not matching:
                        continue
                    found.update(matching)
                    source = op.get("operationId")
                    if selected:
                        if source not in selected:
                            continue
                        remaining.discard(source)
                    if isinstance(source, str):
                        route = f"{key.upper()} {path}"
                        previous = self._routes.setdefault(source, route)
                        if previous != route:
                            raise UnsupportedContractError(
                                f"Duplicate operation ID {source}: {previous} and {route}"
                            )
                item[key] = op
            paths[path] = item
        if missing := wanted - found:
            raise ConfigurationError(
                "Unknown include-tags: " + ", ".join(sorted(missing))
            )
        if remaining:
            raise ConfigurationError(
                "Unknown or excluded include-operations: "
                + ", ".join(sorted(remaining))
            )
        return {**document, "paths": paths}

    def resolve(
        self, source: str, path: tuple[str, ...], session: tuple[str, ...] | None
    ) -> tuple[str, ...]:
        if source in self.entries:
            raise UnsupportedContractError(f"Duplicate operation ID: {source}")
        if source in self._aliases:
            alias = self._aliases[source]
            if not isinstance(alias, str):
                raise ConfigurationError(f"Invalid client name for {source}: {alias!r}")
            path = tuple(alias.split("."))
        member = ".".join(path)
        entry: dict[str, str] = {}
        if session:
            entry["session"] = ".".join(session)
            path_with_session = (*session, "connect()", *path[len(session) :])
            member = ".".join(path_with_session)
        elif source.startswith(("http:", "sse:")):
            route = self._routes.get(source.partition(":")[2])
            if route is not None:
                entry["route"] = route
        entry["client"] = member
        self._reserve(member, source)
        self.entries[source] = entry
        return path

    def validate(self) -> None:
        if missing := self._aliases.keys() - self.entries.keys():
            raise ConfigurationError(
                "Unknown operation-names: " + ", ".join(sorted(missing))
            )

    def _reserve(self, member: str, source: str) -> None:
        previous = self._members.get(member) or self._namespaces.get(member)
        parts = member.split(".")
        for index in range(1, len(parts)):
            prefix = ".".join(parts[:index])
            previous = previous or self._members.get(prefix)
            self._namespaces.setdefault(prefix, source)
        if previous:
            raise ClientNameError(
                f"Client member collision at {member}: {previous} and {source}; set operation-names"
            )
        self._members[member] = source
