from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import (
    get_dependant,
    get_flat_params,
)
from pydantic import BaseModel, Field, JsonValue, TypeAdapter
from starlette.routing import compile_path

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integration import IntegrationRoute, attached_route

from .signaling import Direction, Offerer


class QueryInput(BaseModel):
    value_schema: dict[str, JsonValue] = Field(serialization_alias="schema")
    required: bool


class SessionContract(BaseModel):
    feature: str
    name: str
    path: str
    parameters: dict[str, dict[str, JsonValue]]
    query: dict[str, QueryInput]
    connection_timeout_ms: int | float = Field(
        serialization_alias="connectionTimeoutMs"
    )
    offerer: Offerer
    audio: Direction
    video: Direction


class WebRTCExporter:
    kind = "webrtc"

    def export(
        self, app: FastAPI, routes: Sequence[tuple[str, Any]], *, base_url: str
    ) -> dict[str, JsonValue]:
        sessions: list[JsonValue] = []
        for path, route in routes:
            session = attached_route(route.endpoint)
            assert isinstance(session, MountedSession)
            sessions.append(session.describe(path).model_dump(by_alias=True))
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

    def describe(self, path: str) -> SessionContract:
        _, template, converters = compile_path(path)
        fields = get_dependant(path=template, call=self.factory)
        annotations = {
            field.name: TypeAdapter(field.field_info.rebuild_annotation()).json_schema()
            for field in fields.path_params
        }
        parameters: dict[str, dict[str, JsonValue]] = {
            name: annotations.get(name, {"type": "string"}) for name in converters
        }
        query: dict[str, QueryInput] = {}
        for field in get_flat_params(Dependant(query_params=fields.query_params)):
            name = field.alias
            parameter = QueryInput(
                value_schema=TypeAdapter(
                    field.field_info.rebuild_annotation()
                ).json_schema(),
                required=field.field_info.is_required(),
            )
            if name in parameters or (name in query and query[name] != parameter):
                raise ConfigurationError(
                    f"Ambiguous WebRTC input {name!r} at {template}"
                )
            query[name] = parameter
        return SessionContract(
            feature=self.feature,
            name=self.factory.__name__,
            path=template,
            parameters=parameters,
            query=query,
            connection_timeout_ms=self.connection_timeout_seconds * 1000,
            offerer=self.offerer,
            audio=self.audio,
            video=self.video,
        )
