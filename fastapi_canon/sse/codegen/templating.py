from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, cast

from fastapi_canon.codegen import template_environment

if TYPE_CHECKING:
    from jinja2 import Environment


def environment() -> Environment:
    return template_environment("fastapi_canon.sse.codegen", trim_blocks=True)


def add_filters(env: Environment, **filters: Callable[..., Any]) -> None:
    cast(dict[str, Callable[..., Any]], env.filters).update(filters)
