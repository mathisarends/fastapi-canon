from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_dependant  # noqa: TID251 -- FastAPI has no public API for its dependency graph
from pydantic import BaseModel, Field, JsonValue, TypeAdapter
from starlette.routing import compile_path

from fastapi_canon.error.delivery import close_code
from fastapi_canon.error.registry import AnyError, ErrorRegistry
from fastapi_canon.errors import ConfigurationError, FeatureConfigurationError
from fastapi_canon.integration import IntegrationRoute, attached_route
from fastapi_canon.openapi import AnnotateBrands
from fastapi_canon.traversal import iter_path_types, query_inputs
from fastapi_canon.validation import is_operation_name, operation_name_error
from fastapi_canon.websockets.closing import MAX_CLOSE_REASON_BYTES

from .peer import Peer
from .signaling import SUBPROTOCOL, Direction, Offerer

type PeerFactory = Callable[..., AsyncIterator[Peer]]


def session_name(namespace: str | None, name: str) -> str:
    if not is_operation_name(name):
        raise FeatureConfigurationError(
            f"Invalid WebRTC session name: {operation_name_error(name)}"
        )
    return f"{namespace}.{name}" if namespace else name


def session_errors(path: str, errors: tuple[AnyError, ...]) -> ErrorRegistry:
    for error in errors:
        if len(error.code.encode()) > MAX_CLOSE_REASON_BYTES:
            raise FeatureConfigurationError(
                f"WebRTC close reason {error.code!r} on {path!r} exceeds "
                f"{MAX_CLOSE_REASON_BYTES} UTF-8 bytes"
            )
    return ErrorRegistry(errors=errors)


class QueryInput(BaseModel):
    value_schema: dict[str, JsonValue] = Field(serialization_alias="schema")
    required: bool


class SessionError(BaseModel):
    status: int
    code: str
    title: str
    close_code: int = Field(serialization_alias="closeCode")


class SessionContract(BaseModel):
    feature: str
    name: str
    path: str
    subprotocol: str = SUBPROTOCOL
    parameters: dict[str, dict[str, JsonValue]]
    query: dict[str, QueryInput]
    errors: list[SessionError]
    connection_timeout_ms: int | float = Field(
        serialization_alias="connectionTimeoutMs"
    )
    offerer: Offerer
    renegotiation: bool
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
    ice_provider: Callable[..., object] | None
    raises: tuple[AnyError, ...]
    offerer: Offerer
    renegotiation: bool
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
        sources = [admission, get_dependant(path=template, call=self.factory)]
        if self.ice_provider is not None:
            sources.append(get_dependant(path=template, call=self.ice_provider))
        parameters = _path_inputs(template, sources)
        for name in converters:
            parameters.setdefault(name, {"type": "string"})
        query = _query_inputs(template, sources)
        if repeated := parameters.keys() & query.keys():
            raise ConfigurationError(
                f"Ambiguous WebRTC input {min(repeated)!r} at {template}"
            )
        errors = [
            SessionError(
                code=error.code,
                status=error.status,
                title=error.title,
                close_code=close_code(error.status),
            )
            for error in self.raises
        ]
        return SessionContract(
            feature=self.feature,
            name=self.name,
            path=template,
            parameters=parameters,
            query=query,
            errors=errors,
            connection_timeout_ms=self.connection_timeout_seconds * 1000,
            offerer=self.offerer,
            renegotiation=self.renegotiation,
            audio=self.audio,
            video=self.video,
        )


def _path_inputs(
    path: str, sources: Sequence[Dependant]
) -> dict[str, dict[str, JsonValue]]:
    brands = AnnotateBrands({})
    inputs: dict[str, dict[str, JsonValue]] = {}
    for source in sources:
        for name, annotation in iter_path_types(source):
            schema = TypeAdapter[Any](annotation).json_schema()
            brands(annotation, schema, output=False)
            if inputs.setdefault(name, schema) != schema:
                raise ConfigurationError(
                    f"Ambiguous WebRTC path input {name!r} at {path}"
                )
    return inputs


def _query_inputs(path: str, sources: Sequence[Dependant]) -> dict[str, QueryInput]:
    brands = AnnotateBrands({})
    inputs: dict[str, QueryInput] = {}
    for source in sources:
        for name, field in query_inputs(source).items():
            schema = dict(field.schema)
            brands(field.annotation, schema, output=False)
            value = QueryInput(value_schema=schema, required=field.required)
            if inputs.setdefault(name, value) != value:
                raise ConfigurationError(
                    f"Ambiguous WebRTC query input {name!r} at {path}"
                )
    return inputs
