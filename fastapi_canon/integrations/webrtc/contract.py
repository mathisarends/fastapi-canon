from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.utils import get_dependant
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

    @property
    def owner_feature(self) -> str:
        return self.feature

    @property
    def contract(self) -> WebRTCExporter:
        return WebRTCExporter()

    def describe(self, path: str) -> dict[str, JsonValue]:
        _, template, converters = compile_path(path)
        fields = get_dependant(path=template, call=self.factory).path_params
        annotations = {
            field.name: TypeAdapter(field.field_info.annotation or str).json_schema()
            for field in fields
        }
        parameters: dict[str, JsonValue] = {
            name: annotations.get(name, {"type": "string"}) for name in converters
        }
        return {
            "feature": self.feature,
            "name": self.factory.__name__,
            "path": template,
            "parameters": parameters,
            "offerer": self.offerer,
            "audio": self.audio,
            "video": self.video,
        }
