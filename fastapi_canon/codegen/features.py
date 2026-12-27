from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from pydantic import JsonValue

from .errors import ClientNameError
from .http_contract import HTTP_METHODS
from .identifiers import schema_name
from .models import SdkModels
from .openapi import resolve_pointer, resolve_ref
from .operations import SdkOperations
from .streams import SdkStreams

type FeaturePath = tuple[str, ...]
_RESERVED = frozenset(
    {
        "client",
        "context",
        "transport",
        "models",
        "errors",
        "events",
        "forms",
        "operations",
    }
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SdkInputs:
    models: SdkModels
    names: SdkOperations
    streams: SdkStreams


class Features:
    def __init__(
        self, documents: Mapping[str, Any], models: SdkModels, names: SdkOperations
    ) -> None:
        self.children: dict[FeaturePath, set[str]] = {(): set()}
        self.owners: dict[str, FeaturePath] = {}
        self.events: set[str] = set()
        self.operations = self._paths(names)
        self._assign(documents, models)

    def use(self, name: str, path: FeaturePath) -> None:
        previous = self.owners.setdefault(name, path)
        while path != previous[: len(path)]:
            path = path[:-1]
        self.owners[name] = path

    def owner(self, name: str) -> FeaturePath:
        return self.owners.get(name, ())

    def group(self, source: str) -> str:
        return schema_name(self.operations[source][-1])

    def _paths(self, names: SdkOperations) -> dict[str, FeaturePath]:
        paths = {
            source: tuple(entry["client"].replace(".connect().", ".").split("."))
            for source, entry in names.entries.items()
        }
        for path in paths.values():
            self._include(path[:-1])
        return paths

    def _assign(self, documents: Mapping[str, Any], models: SdkModels) -> None:
        for source, value in _operations(documents):
            if source not in self.operations:
                continue
            path = self.operations[source][:-1]
            rpc = source.startswith("websocket:")
            document = documents["openrpc" if rpc else "openapi"]
            for name in _references(document, value):
                raw = models.websocket.get(name, name) if rpc else name
                self.use(models.names.get(raw, raw), path)
            if source.startswith("sse:") or "payload" in value:
                self._events(document, value, models)
        for raw, base in models.embedded.items():
            first, second = models.names[raw], models.names[base]
            self.use(second, self.owner(first))
            self.use(first, self.owner(second))

    def _events(
        self, document: dict[str, Any], operation: dict[str, Any], models: SdkModels
    ) -> None:
        payload = operation.get(
            "payload",
            operation.get("responses", {})
            .get("200", {})
            .get("content", {})
            .get("text/event-stream", {}),
        )
        for name in _references(document, payload):
            if name in models.names and not models.schemas[name].get("x-canon-problem"):
                self.events.add(models.names[name])

    def _include(self, path: FeaturePath) -> None:
        for index, name in enumerate(path):
            siblings = self.children[path[:index]]
            if name in siblings:
                continue
            folded = name.casefold()
            if folded in _RESERVED or any(
                other.casefold() == folded for other in siblings
            ):
                raise ClientNameError(
                    f"SDK package collision at {'.'.join(path[: index + 1])}; "
                    "set operation-names"
                )
            siblings.add(name)
            self.children[path[: index + 1]] = set()


def directory(path: FeaturePath) -> str:
    return "/".join((*path, ""))


def _operations(
    documents: Mapping[str, Any],
) -> Iterator[tuple[str, dict[str, JsonValue]]]:
    http = documents["openapi"]
    for raw in http.get("paths", {}).values():
        item = resolve_ref(http, raw)
        for key, operation in item.items():
            if key in HTTP_METHODS and "operationId" in operation:
                value = {**operation, "path_parameters": item.get("parameters", [])}
                for protocol in ("http", "sse"):
                    yield protocol + ":" + operation["operationId"], value
    rpc = documents.get("openrpc", {})
    for group in (
        "methods",
        "x-canon-streams",
        "x-canon-binary-streams",
        "x-canon-sockets",
    ):
        for member in rpc.get(group, ()):
            yield "websocket:" + member["name"], member
    for session in documents.get("webrtc", {}).get("sessions", ()):
        yield "webrtc:" + session["name"], session


def _references(document: dict[str, Any], node: object) -> Iterator[str]:
    pending = [node]
    seen: set[str] = set()
    while pending:
        item = pending.pop()
        match item:
            case list():
                pending.extend(item)
            case dict():
                pending.extend(item.values())
                if isinstance(brand := item.get("x-canon-brand"), str):
                    yield brand
                ref = item.get("$ref")
                if (
                    not isinstance(ref, str)
                    or not ref.startswith("#/components/")
                    or ref in seen
                ):
                    continue
                seen.add(ref)
                if ref.startswith("#/components/schemas/"):
                    yield (
                        unquote(ref.split("/")[3]).replace("~1", "/").replace("~0", "~")
                    )
                pending.append(resolve_pointer(document, ref))
