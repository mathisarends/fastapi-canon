from __future__ import annotations

import re
import sys
from collections.abc import Callable
from functools import partial
from inspect import Parameter, Signature, signature, unwrap
from typing import Any, get_args, get_type_hints

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.service import Service

_POSITIONAL = (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD)
_VARIADIC = (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)


def takes_service(sdk: Callable[..., object]) -> bool:
    try:
        parameters = tuple(_signature(sdk).parameters.values())
    except (TypeError, ValueError):
        return False
    accepts = bool(parameters) and _accepts_service(sdk, parameters[0])
    for parameter in parameters[1:] if accepts else parameters:
        if parameter.default is parameter.empty and parameter.kind not in _VARIADIC:
            raise FeatureConfigurationError(
                f"sdk requires {parameter.name!r}, but a factory may only require "
                "the Service"
            )
    return accepts


def _signature(target: Callable[..., object]) -> Signature:
    if sys.version_info >= (3, 14):
        from inspect import Format

        return signature(target, annotation_format=Format.FORWARDREF)
    return signature(target)


def _accepts_service(sdk: Callable[..., object], parameter: Parameter) -> bool:
    if parameter.kind not in _POSITIONAL:
        return False
    if parameter.annotation is parameter.empty:
        return parameter.default is parameter.empty

    def holder() -> None: ...

    holder.__annotations__ = {"service": parameter.annotation}
    try:
        hint = get_type_hints(holder, globalns=_namespace(sdk))["service"]
    except (NameError, AttributeError, TypeError):
        return re.search(r"\bService\b", str(parameter.annotation)) is not None
    return Service in (hint, *get_args(hint))


# smelt: ignore-next[typing/untyped-dict-return] -- module globals of the factory
def _namespace(sdk: Callable[..., object]) -> dict[str, Any]:
    while isinstance(sdk, partial):
        sdk = sdk.func
    target = unwrap(sdk)
    if not hasattr(target, "__globals__"):
        target = type(target).__call__
    return getattr(target, "__globals__", {})
