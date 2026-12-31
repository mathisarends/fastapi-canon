import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import quote, urlencode

from pydantic import BaseModel, TypeAdapter
from pydantic_core import to_jsonable_python

from automation_client.transport.problem import ProblemError

from .errors import WebSocketRemoteError
from .transport import ClientTransport

type WebSocketStreamOverflowHandler = Callable[
    [str | None, int, Literal["transport", "subscriber"]], None
]


class WebSocketConnectionState(StrEnum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class WebSocketContractInfo:
    title: str
    version: str
    protocol_version: int | None = None


@dataclass(frozen=True, slots=True)
class WebSocketRouteInfo[ParamsT: BaseModel | None, ResultT]:
    method: str
    result_adapter: TypeAdapter[ResultT]
    connection: str | None = None
    idempotent: bool = False
    params_adapter: TypeAdapter[Any] | None = None


@dataclass(slots=True)
class WebSocketClientCallOutcome:
    result: Any = None
    error: BaseException | None = None
    duration_seconds: float = 0.0


@dataclass(slots=True)
class WebSocketClientCall:
    route: WebSocketRouteInfo[Any, Any]
    params: "JsonValue"
    attempt: int
    call_id: str
    connection: str | None = None
    transport: ClientTransport | None = None
    outcome: WebSocketClientCallOutcome | None = None
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def duration_seconds(self) -> float | None:
        return None if self.outcome is None else self.outcome.duration_seconds


@dataclass(frozen=True, slots=True)
class WebSocketStreamInfo[PayloadT]:
    method: str
    payload_adapter: TypeAdapter[PayloadT]
    connection: str | None = None
    error_mapper: (
        Callable[[int, str, str, Any, Any], WebSocketRemoteError | ProblemError[Any]]
        | None
    ) = None


@dataclass(frozen=True, slots=True)
class WebSocketConnectionVariable:
    default: str
    description: str = ""
    enum: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.enum and self.default not in self.enum:
            raise ValueError(
                "The connection variable default must be one of its enum values"
            )


@dataclass(frozen=True, slots=True)
class WebSocketTransportDescriptor:
    type: str
    message_encoding: str | None = None
    subprotocols: tuple[str, ...] = ()
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", MappingProxyType(dict(self.options)))


@dataclass(frozen=True, slots=True)
class WebSocketConnectionInfo:
    name: str
    url: str
    summary: str = ""
    description: str = ""
    variables: Mapping[str, WebSocketConnectionVariable] = field(default_factory=dict)
    transport: WebSocketTransportDescriptor | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "variables", MappingProxyType(dict(self.variables)))

    def resolve(
        self, values: Mapping[str, object] | None = None, /, **kwargs: object
    ) -> str:
        return resolve_url_template(
            f"connection {self.name!r}",
            self.url,
            self.variables,
            {**dict(values or {}), **kwargs},
        )


def resolve_url_template(
    subject: str,
    template: str,
    variables: Mapping[str, WebSocketConnectionVariable],
    values: Mapping[str, object],
    *,
    query: Mapping[str, object] | None = None,
) -> str:
    """Fill one URL template, percent-encoding values after its origin."""
    supplied = {
        name: _scalar(value) for name, value in values.items() if value is not None
    }
    unknown = sorted(set(supplied) - set(variables))
    if unknown:
        raise ValueError(f"Unknown variables for {subject}: {', '.join(unknown)}")
    origin = f"{template}/".index("/", template.find("//") + 2)

    def replace(match: re.Match[str]) -> str:
        name = match[1]
        if name not in supplied:
            if name not in variables or variables[name].default == match[0]:
                raise ValueError(f"Missing URL variable {name!r} for {subject}")
            return variables[name].default
        value = supplied[name]
        enum = variables[name].enum
        if enum and value not in enum:
            raise ValueError(
                f"Invalid value {value!r} for variable {name!r} of {subject}; "
                f"expected one of {enum!r}"
            )
        if match.start() < origin:
            return value
        if value in (".", ".."):
            raise ValueError(f"Invalid path segment for {name!r}")
        return quote(value, safe="")

    url = re.sub(r"\{([^{}]+)\}", replace, template)
    pairs = [
        (name, _scalar(item))
        for name, value in (query or {}).items()
        for item in (value if isinstance(value, list) else [value])
        if item is not None
    ]
    if not pairs:
        return url
    return f"{url}{'&' if '?' in url else '?'}{urlencode(pairs)}"


def _scalar(value: object) -> str:
    text = to_jsonable_python(value)
    return str(text).lower() if isinstance(text, bool) else str(text)


type JsonValue = (
    bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"] | None
)
