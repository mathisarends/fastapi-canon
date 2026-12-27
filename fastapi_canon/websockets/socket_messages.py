from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Self

from pydantic import TypeAdapter
from pydantic_core import SchemaValidator


@dataclass(frozen=True, slots=True)
class SocketMessages:
    client: TypeAdapter[Any]
    server: TypeAdapter[Any]
    output_validator: SchemaValidator
    incoming: Any
    outgoing: Any

    @classmethod
    def create(cls, incoming: Any, outgoing: Any) -> Self:
        client, server = TypeAdapter(incoming), TypeAdapter(outgoing)
        schema = deepcopy(server.core_schema)
        _revalidate_models(schema)
        return cls(client, server, SchemaValidator(schema), incoming, outgoing)

    def receive(self, message: str | bytes) -> Any:
        return self.client.validate_json(message, strict=True)

    def send(self, message: Any) -> str:
        validated = self.output_validator.validate_python(message, strict=True)
        return self.server.dump_json(
            validated, by_alias=True, warnings="error"
        ).decode()


def _revalidate_models(value: Any) -> None:
    match value:
        case dict():
            if value.get("type") == "model":
                value["config"] = {
                    **value.get("config", {}),
                    "revalidate_instances": "always",
                }
            elif value.get("type") == "dataclass":
                value["revalidate_instances"] = "always"
            for child in value.values():
                _revalidate_models(child)
        case list() | tuple():
            for child in value:
                _revalidate_models(child)
