from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_dependant  # noqa: TID251 -- FastAPI has no public API for its dependency graph
from pydantic import BaseModel, Field, JsonValue, TypeAdapter
from starlette.routing import compile_path

from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import IntegrationRoute, attached_route
from fastapi_canon.traversal import query_inputs
from fastapi_canon.validation import is_operation_name, operation_name_error

from .peer import Peer
from .signaling import Direction, Offerer

type PeerFactory = Callable[..., AsyncIterator[Peer]]


def session_name(namespace: str | None, name: str) -> str:
    if not is_operation_name(name):
        raise FeatureConfigurationError(
            f"Invalid WebRTC session name: {operation_name_error(name)}"
        )
    return f"{namespace}.{name}" if namespace else name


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
        self,
        app: FastAPI,  # noqa: ARG002 -- the exporter protocol passes it
        routes: Sequence[tuple[str, Any]],
        *,
        base_url: str,  # noqa: ARG002 -- the exporter protocol passes it
    ) -> dict[str, JsonValue]:
        sessions: list[JsonValue] = []
        for path, route in routes:
            session = attached_route(route.endpoint)
            assert isinstance(session, MountedSession)
            admission = getattr(route, "dependant", Dependant())
            contract = session.describe(path, admission)
            sessions.append(contract.model_dump(by_alias=True))
        return {"sessions": sessions}


@dataclass(frozen=True, slots=True)
class MountedSession(IntegrationRoute):
    feature: str
    name: str
    factory: PeerFactory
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

    def describe(self, path: str, admission: Dependant) -> SessionContract:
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
        for name, declared in query_inputs(fields, admission).items():
            if name in parameters:
                raise ConfigurationError(
                    f"Ambiguous WebRTC input {name!r} at {template}"
                )
            query[name] = QueryInput(
                value_schema=dict(declared.schema), required=declared.required
            )
        return SessionContract(
            feature=self.feature,
            name=self.name,
            path=template,
            parameters=parameters,
            query=query,
            connection_timeout_ms=self.connection_timeout_seconds * 1000,
            offerer=self.offerer,
            audio=self.audio,
            video=self.video,
        )
