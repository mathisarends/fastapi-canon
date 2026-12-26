from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any, Literal, Protocol, cast, runtime_checkable

from fastapi_canon.errors import ConfigurationError, MissingDependencyError

GROUP = "fastapi_canon.generators"

type ClientLanguage = Literal["python", "typescript"]
type HttpClient = Literal["httpx", "httpx2"]
DEFAULT_HTTP_CLIENT: HttpClient = "httpx2"
type UnknownFields = Literal["ignore", "keep"]
type SdkTransport = Literal["http", "sse", "websocket", "webrtc"]
_CONTRACTS: Mapping[SdkTransport, str] = {
    "http": "openapi",
    "sse": "openapi",
    "websocket": "openrpc",
    "webrtc": "webrtc",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetConfig:
    name: str
    generator: str = "app-sdk"
    language: str = "typescript"
    output: Path | None = None
    package: str = "api_client"
    package_name: str = "app-client"
    client_name: str = "ApiClient"
    transports: tuple[SdkTransport, ...] | None = None
    include_bundles: tuple[str, ...] | None = None
    include_tags: tuple[str, ...] | None = None
    operation_names: Mapping[str, str] = field(default_factory=dict)
    model_names: Mapping[str, str] = field(default_factory=dict)
    http_client: HttpClient = DEFAULT_HTTP_CLIENT
    unknown_fields: UnknownFields = "ignore"
    generate_command: tuple[str, ...] = ()
    check_command: tuple[str, ...] = ()
    timeout_seconds: int = 120
    strict: bool = False
    diagnostics: Path | None = None
    allow_diagnostics: Path | None = None
    include_operations: tuple[str, ...] | None = None
    bindings: tuple[str, ...] = ()
    # smelt: ignore-next[typing/untyped-dict-field] -- keys each generator declares
    options: Mapping[str, Any] = field(default_factory=dict)

    @property
    def sdk_transports(self) -> tuple[SdkTransport, ...]:
        if self.transports is not None:
            return self.transports
        return supported_transports(self.language)

    @property
    def sdk_contracts(self) -> frozenset[str]:
        return frozenset(_CONTRACTS[transport] for transport in self.sdk_transports)


def supported_transports(language: str) -> tuple[SdkTransport, ...]:
    if language == "python":
        return ("http", "sse", "websocket")
    return tuple(_CONTRACTS)


@dataclass(frozen=True, slots=True, kw_only=True)
class Rendering:
    files: Mapping[str, str]
    write: Callable[..., tuple[Path, ...]]


class Generator(Protocol):
    """Render a client for one target from one exported contract document."""

    @property
    def contract(self) -> str:
        """The contract kind this generator reads, such as ``openapi``."""
        ...

    @property
    def settings(self) -> Mapping[str, frozenset[str]]:
        """Accepted target keys per supported language.

        The first language is the default unless ``typescript`` is supported.
        ``generator``, ``language`` and ``output`` are always accepted.
        """
        ...

    def render(
        self, target: TargetConfig, document: dict[str, Any], contracts: Path
    ) -> Rendering:
        """Render *target* from *document*; *contracts* is the contract directory."""
        ...


@runtime_checkable
class ApplicationGenerator(Protocol):
    """Optional extension for generators combining the live app's contracts."""

    optional_contracts: tuple[str, ...]

    def render_application(
        self, target: TargetConfig, documents: dict[str, Any], contracts: Path
    ) -> Rendering:
        """Render *target* from the live app's contract *documents*."""


def contract_kinds() -> frozenset[str]:
    kinds = {"openapi"}
    for name in _registered():
        try:
            generator = load_generator(name)
            kinds.add(generator.contract)
            if isinstance(generator, ApplicationGenerator):
                kinds.update(generator.optional_contracts)
        except (ImportError, TypeError):
            continue
    return frozenset(kinds)


def load_generator(name: str) -> Generator:
    registered = _registered()
    if name not in registered:
        if name in {"sse", "websockets"}:
            transport = "sse" if name == "sse" else "websocket"
            raise ConfigurationError(
                f'Replace generator = "{name}" with transports = ["{transport}"] '
                "and review output, package (Python) or package-name (TypeScript)."
            )
        available = ", ".join(sorted(registered)) or "none"
        raise ConfigurationError(
            f"Unknown generator {name!r}; installed generators: {available}. "
            "Install the extra or package that provides it."
        )
    try:
        generator: object = registered[name].load()
    except ImportError as error:
        raise MissingDependencyError(
            f"Cannot load generator {name!r}: {error}", name=error.name
        ) from error
    if not isinstance(getattr(generator, "contract", None), str) or not callable(
        getattr(generator, "render", None)
    ):
        raise TypeError(f"Generator {name!r} does not implement Generator")
    return cast(Generator, generator)


@cache
def _registered() -> dict[str, EntryPoint]:
    return {point.name: point for point in entry_points(group=GROUP)}
