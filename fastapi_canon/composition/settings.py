from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import APIRouter

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import (
    Integration,
    IntegrationPart,
    LoggingIntegration,
    WebRTCIntegration,
)
from fastapi_canon.validation import is_single_line

if TYPE_CHECKING:
    from fastapi_canon.integrations.logging import Logging


@dataclass(frozen=True, slots=True)
class SharedWebSocket:
    router: APIRouter
    owners: Mapping[str, str]

    @property
    def features(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.owners.values()))


def feature_parts(
    values: Sequence[IntegrationPart], owner: str
) -> tuple[IntegrationPart, ...]:
    name = f"{owner} integrations"
    parts = sequence_items(values, name)
    for index, value in enumerate(parts):
        kind = getattr(type(value), "integration", None)
        if not isinstance(kind, type) or not issubclass(kind, Integration):
            raise FeatureConfigurationError(
                f"{name}[{index}] must be an integration part"
            )
        if issubclass(kind, WebRTCIntegration):
            raise FeatureConfigurationError(
                "Use @router.webrtc(path) to declare a session"
            )
    identities = {id(part) for part in parts}
    if len(identities) != len(parts):
        raise FeatureConfigurationError(f"{owner} duplicates an earlier integration")
    return parts


def declared_integrations(values: Sequence[Integration]) -> tuple[Integration, ...]:
    integrations = sequence_items(values, "integrations")
    seen: dict[type[Integration], int] = {}
    for index, item in enumerate(integrations):
        if not isinstance(item, Integration):
            raise FeatureConfigurationError(
                f"integrations[{index}] must be an Integration instance"
            )
        kind = type(item)
        previous = seen.setdefault(kind, index)
        if previous != index:
            raise FeatureConfigurationError(
                f"integrations[{index}] enables {kind.__name__} again; "
                f"already configured at integrations[{previous}]"
            )
    if sum(issubclass(kind, LoggingIntegration) for kind in seen) > 1:
        raise FeatureConfigurationError(
            "Logging already includes HTTP access logging. Remove AccessLog."
        )
    return integrations


def configured_logging(values: Sequence[Integration]) -> Logging | None:
    logging = find_integration(values, LoggingIntegration)
    if logging is None:
        return None
    from fastapi_canon.integrations.logging import Logging  # noqa: PLC0415 -- load logging only when configured

    return logging if isinstance(logging, Logging) else None


def find_integration[T: Integration](
    values: Sequence[Integration], kind: type[T]
) -> T | None:
    return next((item for item in values if isinstance(item, kind)), None)


def sequence_items[ItemT](
    values: Sequence[ItemT], name: str, *, kind: str | None = None
) -> tuple[ItemT, ...]:
    if not isinstance(values, Sequence) or isinstance(values, str | bytes):
        expected = f" of {kind} instances" if kind else ""
        raise FeatureConfigurationError(f"{name} must be a sequence{expected}")
    return tuple(values)


def unique_instances[ItemT](
    values: Sequence[object], expected_type: type[ItemT], parameter: str
) -> tuple[ItemT, ...]:
    result: list[ItemT] = []
    seen: set[int] = set()
    for index, value in enumerate(values):
        if not isinstance(value, expected_type):
            msg = f"{parameter}[{index}] must be a {expected_type.__name__} instance"
            raise FeatureConfigurationError(msg)
        if id(value) in seen:
            msg = f"{parameter}[{index}] duplicates an earlier instance"
            raise FeatureConfigurationError(msg)
        seen.add(id(value))
        result.append(value)
    return tuple(result)


def single_line_name(value: object, owner: str) -> str:
    if not is_single_line(value):
        raise FeatureConfigurationError(
            f"{owner} name must be a non-empty, single-line string"
        )
    return value
