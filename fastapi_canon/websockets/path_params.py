from __future__ import annotations

import inspect
from collections.abc import Iterable, Iterator
from typing import Annotated, Any, TypeAliasType, get_origin

from fastapi import params as fastapi_params
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    PydanticSchemaGenerationError,
    create_model,
)
from pydantic.fields import FieldInfo

from .errors import ProtocolDefinitionError


class WebSocketPathParams(BaseModel):
    @classmethod
    def missing_path_inputs(
        cls, available: Iterable[str], *, local: bool = False
    ) -> set[str]:
        supplied = set(available)
        missing: set[str] = set()
        for name, field in cls.model_fields.items():
            if local and is_path_parameter(cls.__annotations__.get(name)):
                continue
            inputs = path_input_names(name, field)
            if supplied.isdisjoint(inputs):
                missing.update(inputs)
        return missing


def iter_input_types(model: type[BaseModel]) -> Iterator[tuple[str, Any]]:
    for name, field in model.model_fields.items():
        for alias in path_input_names(name, field):
            yield alias, field.rebuild_annotation()


def path_input_names(name: str, field: FieldInfo) -> tuple[str, ...]:
    match field.validation_alias:
        case AliasChoices() as choices:
            paths = choices.convert_to_aliases()
        case AliasPath() as path:
            paths = [path.path]
        case str() as alias:
            return (alias,)
        case None:
            return (name,)
    flat = tuple(
        path[0] for path in paths if len(path) == 1 and isinstance(path[0], str)
    )
    if not flat:
        raise ProtocolDefinitionError(
            f"URL path parameter {name!r} needs a flat validation alias"
        )
    return flat


def is_path_parameter(annotation: Any) -> bool:
    annotation = resolve_alias(annotation)
    return get_origin(annotation) is Annotated and any(
        isinstance(item, fastapi_params.Path) for item in annotation.__metadata__
    )


def resolve_alias(annotation: Any) -> Any:
    while isinstance(annotation, TypeAliasType):
        annotation = annotation.__value__
    return annotation


def path_params_model(
    function: Any,
    hints: dict[str, Any],
    parameters: list[inspect.Parameter],
    *,
    kind: str = "binary stream",
) -> type[BaseModel] | None:
    if not parameters:
        return None
    fields: dict[str, Any] = {}
    for parameter in parameters:
        if parameter.kind not in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            raise ProtocolDefinitionError(
                f"WebSocket {kind} path parameter {parameter.name!r} must be "
                "passable by name"
            )
        annotation = hints[parameter.name]
        if is_model_type(annotation):
            raise ProtocolDefinitionError(_path_type_message(parameter.name, kind))
        default = (
            ... if parameter.default is inspect.Parameter.empty else parameter.default
        )
        fields[parameter.name] = (annotation, default)
    try:
        return create_model(
            f"{pascal_case(function.__name__)}PathParams",
            __base__=WebSocketPathParams,
            **fields,
        )
    except PydanticSchemaGenerationError as error:
        names = ", ".join(fields)
        raise ProtocolDefinitionError(_path_type_message(names, kind)) from error


def is_model_type(annotation: Any) -> bool:
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def pascal_case(value: str) -> str:
    return "".join(part.capitalize() for part in value.split("_"))


def _path_type_message(name: str, kind: str) -> str:
    kind = kind.removeprefix("WebSocket ")
    return (
        f"WebSocket {kind} parameter {name!r} is not a path variable type; "
        "path variables are scalars such as str, int, UUID, or an Enum, and "
        "dependencies use Inject[T]"
    )
