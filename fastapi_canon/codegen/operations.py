from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import JsonValue

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.openapi import retain_referenced_schemas

from .errors import ClientNameError, GenerationError, UnsupportedContractError
from .http_contract import HTTP_METHODS, success_media
from .identifiers import schema_name
from .openapi import ContractError, is_event_stream, resolve_ref, validate_contract
from .registry import TargetConfig


class ResolvedOperation(NamedTuple):
    path: tuple[str, ...]
    problem_name: str | None


class SdkOperations:
    def __init__(self, aliases: Mapping[str, str]) -> None:
        self._aliases: Mapping[str, str] = aliases
        self._routes: dict[str, str] = {}
        self._members: dict[str, str] = {}
        self._namespaces: dict[str, str] = {}
        self.entries: dict[str, dict[str, str]] = {}
        self.problems: dict[str, tuple[str, ...]] = {}
        self.problem_names: dict[str, str] = {}
        self.inputs: frozenset[str] = frozenset()

    def select(
        self, documents: dict[str, Any], target: TargetConfig, contracts: Path
    ) -> dict[str, dict[str, JsonValue]]:
        required = target.sdk_contracts if target.transports else {"openapi"}
        if missing := required - documents.keys():
            raise GenerationError(
                f"Target {target.name} needs a registered or saved contract for "
                + ", ".join(
                    f"{kind} ({contracts / kind}.json)" for kind in sorted(missing)
                )
            )
        selected = {k: v for k, v in documents.items() if k in target.sdk_contracts}
        if target.bindings and not selected.get("openrpc", {}).get("x-canon-sockets"):
            raise ConfigurationError("Cannot configure bindings without sockets")
        if "openapi" in selected:
            source = selected["openapi"]
            if not isinstance(source, dict):
                raise UnsupportedContractError("Expected an OpenAPI document object")
            selected["openapi"] = self._select_openapi(source, target)
        else:
            selected["openapi"] = {"openapi": "3.1.0", "paths": {}}
        return selected

    def _select_openapi(  # noqa: C901, PLR0912 -- one branch per selection rule
        self, document: dict[str, Any], target: TargetConfig
    ) -> dict[str, JsonValue]:
        try:
            validate_contract(document)
        except ContractError as error:
            raise UnsupportedContractError(str(error)) from error
        wanted = set(target.include_tags or ())
        selected = set(target.include_operations or ())
        remaining = selected.copy()
        found: set[str] = set()
        paths = {}
        for path, raw in document.get("paths", {}).items():
            item = {}
            for key, op in resolve_ref(document, raw).items():
                if key not in HTTP_METHODS or not isinstance(op, dict):
                    item[key] = op
                    continue
                if target.transports is not None:
                    sse = any(map(is_event_stream, success_media(document, op)))
                    if ("sse" if sse else "http") not in target.transports:
                        continue
                matching = wanted.intersection(op.get("tags", [])) if wanted else set()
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
            if HTTP_METHODS.intersection(item):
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
        result = {**document, "paths": paths}
        filtered = wanted or selected or target.transports
        if filtered and "components" in document:
            result["components"] = dict(document["components"])
            retain_referenced_schemas(result)
        return result

    def resolve(
        self,
        source: str,
        path: tuple[str, ...],
        session: tuple[str, ...] | None,
        *,
        map_alias: Callable[[tuple[str, ...], str], tuple[str, ...]] | None = None,
    ) -> ResolvedOperation:
        if source in self.entries:
            raise UnsupportedContractError(f"Duplicate operation ID: {source}")
        if source in self._aliases:
            alias = self._aliases[source]
            if not isinstance(alias, str):
                raise ConfigurationError(f"Invalid client name for {source}: {alias!r}")
            path = tuple(alias.split("."))
            if map_alias is not None:
                path = map_alias(path, source)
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
        self.reserve(member, source)
        name = None
        if self.problems.get(source) or source in self.inputs:
            name = schema_name(".".join(path))
            if name in self.problem_names:
                raise ClientNameError(
                    f"Operation problem name collision at {name}: "
                    f"{self.problem_names[name]} and {source}; set operation-names"
                )
            self.problem_names[name] = source
        self.entries[source] = entry
        return ResolvedOperation(path, name)

    def validate(self) -> None:
        if missing := self._aliases.keys() - self.entries.keys():
            raise ConfigurationError(
                "Unknown operation-names: " + ", ".join(sorted(missing))
            )

    def reserve(self, member: str, source: str) -> None:
        previous = self._members.get(member) or self._namespaces.get(member)
        parts = member.split(".")
        for index in range(1, len(parts)):
            prefix = ".".join(parts[:index])
            previous = previous or self._members.get(prefix)
            self._namespaces.setdefault(prefix, source)
        if previous:
            raise ClientNameError(
                f"Client member collision at {member}: {previous} and {source}; "
                "set operation-names"
            )
        self._members[member] = source
