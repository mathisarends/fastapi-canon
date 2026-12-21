from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (
    get_dependant,
    get_flat_params,
)
from pydantic import JsonValue, TypeAdapter
from starlette.routing import compile_path

from fastapi_canon.integration import IntegrationRoute, attached_route
from fastapi_canon.integrations.webrtc.signaling import Direction, Offerer


class WebRTCExporter:
    kind = "webrtc"

    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, JsonValue]:
        sessions: list[JsonValue] = []
        for path, route in routes:
            session = attached_route(route.endpoint)
            assert isinstance(session, MountedSession)
            sessions.append(session.describe(path))
        return {"sessions": sessions}


@dataclass(frozen=True, slots=True)
class MountedSession(IntegrationRoute):
    feature: str
    factory: Callable[..., object]
    offerer: Offerer
    audio: Direction
    video: Direction
    connection_timeout_seconds: float

    @property
    def owner_feature(self) -> str:
        return self.feature

    @property
    def contract(self) -> WebRTCExporter:
        return WebRTCExporter()

    def describe(self, path: str) -> dict[str, JsonValue]:
        _, template, converters = compile_path(path)
        fields = get_dependant(path=template, call=self.factory)
        annotations = {
            field.name: TypeAdapter(field.field_info.rebuild_annotation()).json_schema()
            for field in fields.path_params
        }
        parameters: dict[str, JsonValue] = {
            name: annotations.get(name, {"type": "string"}) for name in converters
        }
        query: dict[str, JsonValue] = {}
        for field in get_flat_params(Dependant(query_params=fields.query_params)):
            name = field.alias
            parameter: dict[str, JsonValue] = {
                "schema": TypeAdapter(
                    field.field_info.rebuild_annotation()
                ).json_schema(),
                "required": field.field_info.is_required(),
            }
            if name in parameters or (name in query and query[name] != parameter):
                raise ValueError(f"Ambiguous WebRTC input {name!r} at {template}")
            query[name] = parameter
        return {
            "feature": self.feature,
            "name": self.factory.__name__,
            "path": template,
            "parameters": parameters,
            "query": query,
            "connectionTimeoutMs": self.connection_timeout_seconds * 1000,
            "offerer": self.offerer,
            "audio": self.audio,
            "video": self.video,
        }
