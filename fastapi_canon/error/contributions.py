from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from fastapi_canon.error.registry import ErrorRegistry

type RegistryContributions = tuple[ErrorRegistry, ...]


@runtime_checkable
class ErrorRegistrySource(Protocol):
    @property
    def error_registries(self) -> RegistryContributions:
        """Return the error registries this source contributes."""


def error_registries(source: object) -> RegistryContributions:
    if isinstance(source, ErrorRegistrySource):
        return source.error_registries
    return ()


def attach_error_registries(
    endpoint: object, registries: Sequence[ErrorRegistry]
) -> None:
    endpoint.__dict__["error_registries"] = tuple(dict.fromkeys(registries))
