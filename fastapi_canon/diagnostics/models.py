from collections.abc import Callable
from dataclasses import InitVar, dataclass, replace
from typing import Literal

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.service import Service

from .errors import OperationLookupError

type McpKind = Literal["tool", "resource", "prompt"]


@dataclass(frozen=True, slots=True)
class DependencyInfo:
    name: str
    origin: str


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    code: str
    type_uri: str | None
    status: int
    origin: str
    title: str = ""


@dataclass(frozen=True, slots=True)
class OperationInfo:
    feature_name: str
    operation_id: str | None
    path: str
    methods: tuple[str, ...]
    dependencies: tuple[DependencyInfo, ...] = ()
    errors: tuple[ErrorInfo, ...] = ()
    include_in_schema: bool = True
    gates: tuple[str, ...] = ()
    public: bool = False

    def __post_init__(self) -> None:
        _freeze_sequences(self, "methods", "dependencies", "errors", "gates")


@dataclass(frozen=True, slots=True)
class McpOperationInfo:
    feature_name: str
    kind: McpKind
    name: str
    gates: tuple[str, ...] = ()
    errors: tuple[ErrorInfo, ...] = ()
    public: bool = False

    def __post_init__(self) -> None:
        _freeze_sequences(self, "gates", "errors")


@dataclass(frozen=True, slots=True)
class FeatureInfo:
    name: str
    operations: tuple[OperationInfo, ...]
    providers: tuple[str, ...]
    websocket_operations: tuple[OperationInfo, ...] = ()
    uninstrumented_ports: tuple[str, ...] | None = None
    mcp_operations: tuple[McpOperationInfo, ...] = ()

    def __post_init__(self) -> None:
        _freeze_sequences(
            self, "operations", "providers", "websocket_operations", "mcp_operations"
        )
        if self.uninstrumented_ports is not None:
            _freeze_sequences(self, "uninstrumented_ports")


@dataclass(frozen=True, slots=True)
class McpMountInfo:
    feature_name: str
    namespace: str
    gates: tuple[str, ...] = ()
    public: bool = False

    def __post_init__(self) -> None:
        _freeze_sequences(self, "gates")


@dataclass(frozen=True, slots=True)
class McpEndpointInfo:
    path: str
    authenticated: bool
    mounts: tuple[McpMountInfo, ...] = ()

    def __post_init__(self) -> None:
        _freeze_sequences(self, "mounts")


@dataclass(frozen=True, slots=True)
class WebSocketInfo:
    path: str
    kind: Literal["connection", "socket", "binary_stream"]
    methods: tuple[str, ...] = ()
    streams: tuple[str, ...] = ()
    methods_added_late: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_sequences(self, "methods", "streams", "methods_added_late")


class _EndpointIndex:
    __slots__ = ("_endpoints",)

    _endpoints: tuple[Callable[..., object], ...]


@dataclass(frozen=True, slots=True)
class CompositionInfo(_EndpointIndex):
    features: tuple[FeatureInfo, ...]
    operations: tuple[OperationInfo, ...]
    endpoints: InitVar[tuple[Callable[..., object], ...]] = ()
    service: Service | None = None
    mcp_endpoints: tuple[McpEndpointInfo, ...] = ()
    websockets: tuple[WebSocketInfo, ...] = ()

    def __post_init__(self, endpoints: tuple[Callable[..., object], ...]) -> None:
        _freeze_sequences(self, "features", "operations", "mcp_endpoints", "websockets")
        if endpoints and len(endpoints) != len(self.operations):
            raise ConfigurationError(
                "Endpoint references must match the operation descriptions"
            )
        object.__setattr__(self, "_endpoints", tuple(endpoints))

    def operation(self, endpoint: Callable[..., object]) -> OperationInfo:
        if not callable(endpoint):
            raise TypeError(
                "operation() requires an HTTP endpoint callable; use "
                "operation_by_id() for IDs"
            )
        matches = tuple(
            operation
            for candidate, operation in zip(
                self._endpoints, self.operations, strict=False
            )
            if candidate is endpoint
        )
        if len(matches) != 1:
            hint = "" if matches else ". Find WebSocket operations by ID"
            raise OperationLookupError(
                f"Expected one HTTP operation for endpoint, found {len(matches)}"
                f"{_locations(matches)}{hint}"
            )
        return matches[0]

    def operation_by_id(self, operation_id: str) -> OperationInfo:
        operations = list(self.operations)
        for feature in self.features:
            operations.extend(feature.websocket_operations)
        matches = tuple(op for op in operations if op.operation_id == operation_id)
        if len(matches) != 1:
            raise OperationLookupError(
                f"Expected one operation {operation_id!r}, found {len(matches)}"
                f"{_locations(matches)}"
            )
        return matches[0]


def extend_composition(
    description: CompositionInfo,
    application: FeatureInfo,
    *,
    endpoints: tuple[Callable[..., object], ...],
    websockets: tuple[WebSocketInfo, ...],
) -> CompositionInfo:
    features = description.features
    if application.operations or application.websocket_operations:
        observed = any(item.uninstrumented_ports is not None for item in features)
        ports: tuple[str, ...] | None = () if observed else None
        features = (*features, replace(application, uninstrumented_ports=ports))
    return replace(
        description,
        features=features,
        operations=(*description.operations, *application.operations),
        endpoints=(*description._endpoints, *endpoints),
        websockets=websockets,
    )


@dataclass(frozen=True, slots=True)
class CheckIssue:
    code: str
    message: str
    hint: str
    severity: Literal["error", "warning"] = "error"
    feature_names: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.severity not in {"error", "warning"}:
            raise ConfigurationError("Check severity must be error or warning")
        _freeze_sequences(self, "feature_names", "locations")


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: Literal["passed", "failed", "incomplete", "skipped"]
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"passed", "failed", "incomplete", "skipped"}:
            raise ConfigurationError("Invalid check status")


@dataclass(frozen=True, slots=True)
class CheckReport:
    issues: tuple[CheckIssue, ...]
    checks: tuple[CheckResult, ...]

    def __post_init__(self) -> None:
        _freeze_sequences(self, "issues", "checks")

    @property
    def has_errors(self) -> bool:
        return any(issue.severity == "error" for issue in self.issues)

    @property
    def complete(self) -> bool:
        return all(
            check.status not in {"incomplete", "skipped"} for check in self.checks
        )


def qualified_name(value: object) -> str:
    subject = value if hasattr(value, "__qualname__") else type(value)
    return (
        f"{getattr(subject, '__module__', '')}.{getattr(subject, '__qualname__', '')}"
    )


def _locations(operations: tuple[OperationInfo, ...]) -> str:
    if not operations:
        return ""
    names = (f"{'|'.join(item.methods)} {item.path}" for item in operations)
    return f": {', '.join(names)}"


def _freeze_sequences(instance: object, *names: str) -> None:
    for name in names:
        object.__setattr__(instance, name, tuple(getattr(instance, name)))
