import builtins
import inspect
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from types import MappingProxyType
from typing import Any, Self, cast, get_type_hints, overload

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.alias_generators import to_snake

from fastapi_canon.errors import ErrorConfigurationError
from fastapi_canon.validation import is_single_line

from .types import (
    CODE_PATTERN,
    Detail,
    Extensions,
    Headers,
    JsonValue,
    OpenAPIHeader,
    is_absolute_uri,
)

_RESERVED_MEMBERS = frozenset({"type", "title", "status", "detail", "instance", "code"})
_EXCEPTION_SUFFIX = re.compile(r"(?<=.)(?:Error|Exception)$")
_HEADER_NAME_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_FORBIDDEN_RESPONSE_HEADERS = frozenset(
    {"connection", "content-length", "content-type", "transfer-encoding"}
)


type Data[E: Exception] = type | Callable[[E], object] | None


@dataclass(frozen=True, slots=True)
class ProblemData:
    model: type
    names: tuple[str, ...]
    adapter: TypeAdapter[Any]
    convert: Callable[[Any], object] | None

    @classmethod
    def compile(
        cls, data: Data[Any], *, extensions: object, model_type: type | None
    ) -> Self | None:
        if data is None:
            return None
        if extensions is not None or model_type is not None:
            raise ErrorConfigurationError("Choose data= or extensions=")
        if not callable(data):
            raise ErrorConfigurationError("data= expects a type or converter")
        convert = None if isinstance(data, type) else data
        model = data if convert is None else get_type_hints(convert).get("return")
        if not isinstance(model, type):
            raise ErrorConfigurationError("data= converter needs a return annotation")
        if issubclass(model, BaseModel):
            names = tuple(model.model_fields)
        elif is_dataclass(model):
            names = tuple(field.name for field in fields(model) if field.init)
        else:
            raise ErrorConfigurationError("data= expects a dataclass or Pydantic model")
        adapter = TypeAdapter[Any](model)
        schema = adapter.json_schema(mode="serialization", by_alias=True)
        if "properties" not in schema or _RESERVED_MEMBERS.intersection(
            schema["properties"]
        ):
            raise ErrorConfigurationError(
                "data= must describe an object without reserved members"
            )
        return cls(model, names, adapter, convert)

    def render(self, error: Exception) -> dict[str, JsonValue]:
        source = self.convert(error) if self.convert is not None else error
        if isinstance(source, BaseModel) and isinstance(source, self.model):
            validated = source
        else:
            missing = object()
            values = {
                name: value
                for name in self.names
                if (value := getattr(source, name, missing)) is not missing
            }
            validated = self.adapter.validate_python(
                values, by_name=True, by_alias=False
            )
        exclude = (
            set(validated.model_extra or ())
            if isinstance(validated, BaseModel)
            else None
        )
        return cast(
            dict[str, JsonValue],
            self.adapter.dump_python(
                validated,
                mode="json",
                by_alias=True,
                exclude=exclude,
            ),
        )


@dataclass(frozen=True, slots=True, eq=False, init=False, kw_only=True)
class Error[ExceptionT: Exception]:
    error: builtins.type[ExceptionT]
    status: int
    code: str
    title: str
    type: str | None = None
    detail: Detail[ExceptionT] = None
    data: ProblemData | None = None
    extensions_model: builtins.type[BaseModel] | None = None
    extensions: Extensions[ExceptionT] = None
    headers: Headers[ExceptionT] = None
    openapi_headers: Mapping[str, OpenAPIHeader] | None = None
    description: str | None = None
    example: Mapping[str, JsonValue] | None = None
    schema_name: str | None = None

    def __init__(
        self,
        *,
        error: builtins.type[ExceptionT],
        status: int,
        code: str,
        title: str | None = None,
        type: str | None = None,
        detail: Detail[ExceptionT] = None,
        data: Data[ExceptionT] = None,
        extensions_model: builtins.type[BaseModel] | None = None,
        extensions: Extensions[ExceptionT] = None,
        headers: Headers[ExceptionT] = None,
        openapi_headers: Mapping[str, OpenAPIHeader] | None = None,
        description: str | None = None,
        example: Mapping[str, JsonValue] | None = None,
        schema_name: str | None = None,
    ) -> None:
        object.__setattr__(self, "error", error)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "code", code)
        object.__setattr__(self, "title", title)
        object.__setattr__(self, "type", type)
        object.__setattr__(self, "detail", detail)
        object.__setattr__(self, "extensions_model", extensions_model)
        object.__setattr__(
            self,
            "data",
            ProblemData.compile(
                data, extensions=extensions, model_type=extensions_model
            ),
        )
        object.__setattr__(self, "extensions", extensions)
        object.__setattr__(self, "headers", headers)
        object.__setattr__(self, "openapi_headers", openapi_headers)
        object.__setattr__(self, "description", description)
        object.__setattr__(self, "example", example)
        object.__setattr__(self, "schema_name", schema_name)
        self.__post_init__()

    def __post_init__(self) -> None:
        self._validate_identity()
        self._validate_detail()
        self._validate_extensions()
        self._validate_headers()
        self._validate_documentation()

    @property
    def effective_schema_name(self) -> str:
        if self.schema_name is not None:
            return self.schema_name
        return "".join(part.capitalize() for part in self.code.split("_")) + "Problem"

    def _validate_identity(self) -> None:
        exception: object = self.error
        status: object = self.status
        code: object = self.code
        title: object = self.title
        problem_type: object = self.type

        if not isinstance(exception, builtins.type) or not issubclass(
            exception, Exception
        ):
            msg = "error must be an Exception subclass"
            raise ErrorConfigurationError(msg)
        if (
            not isinstance(status, int)
            or isinstance(status, bool)
            or not 400 <= status <= 599
        ):
            msg = "status must be between 400 and 599"
            raise ErrorConfigurationError(msg)
        if not isinstance(code, str) or CODE_PATTERN.fullmatch(code) is None:
            msg = "code must match ^[a-z][a-z0-9_]{2,}$"
            raise ErrorConfigurationError(msg)
        if title is None:
            title = code.replace("_", " ").capitalize()
            object.__setattr__(self, "title", title)
        if not is_single_line(title):
            msg = "title must be a non-empty, single-line string"
            raise ErrorConfigurationError(msg)
        if problem_type is not None and (
            not isinstance(problem_type, str) or not is_absolute_uri(problem_type)
        ):
            msg = "type must be an absolute URI without a fragment"
            raise ErrorConfigurationError(msg)

    def _validate_detail(self) -> None:
        detail: object = self.detail
        if detail is not None and not isinstance(detail, str) and not callable(detail):
            msg = "detail must be a string, callable, or None"
            raise ErrorConfigurationError(msg)

    def _validate_extensions(self) -> None:  # noqa: C901 -- one branch per response form
        model: object = self.extensions_model
        extensions: object = self.extensions

        if model is not None and (
            not isinstance(model, builtins.type) or not issubclass(model, BaseModel)
        ):
            msg = "extensions_model must be a Pydantic BaseModel subclass"
            raise ErrorConfigurationError(msg)
        if model is not None:
            self._validate_extension_model(model)

        if extensions is None:
            if model is not None:
                msg = "extensions is required when extensions_model is provided"
                raise ErrorConfigurationError(msg)
            return

        if not isinstance(extensions, Mapping):
            if not callable(extensions):
                msg = "extensions must be a mapping, callable, or None"
                raise ErrorConfigurationError(msg)
            if model is None:
                self._infer_extension_model(extensions)
            return

        overlap = _RESERVED_MEMBERS.intersection(extensions)
        if overlap:
            names = ", ".join(sorted(overlap))
            msg = f"extensions must not redefine reserved members: {names}"
            raise ErrorConfigurationError(msg)

        frozen_extensions = freeze_json_mapping(extensions, path="extensions")
        if model is not None:
            try:
                validated = model.model_validate(dict(frozen_extensions))
            except ValidationError as error:
                msg = "static extensions do not validate against extensions_model"
                raise ErrorConfigurationError(msg) from error
            serialized = cast(
                dict[str, JsonValue],
                validated.model_dump(mode="json", by_alias=True),
            )
            frozen_extensions = freeze_json_mapping(serialized, path="extensions")
        object.__setattr__(self, "extensions", frozen_extensions)

    def _infer_extension_model(self, renderer: Callable[..., object]) -> None:
        inferred = _returned_model(renderer)
        if inferred is None:
            msg = (
                "callable extensions require extensions_model or a "
                "BaseModel return annotation"
            )
            raise ErrorConfigurationError(msg)
        self._validate_extension_model(inferred)
        object.__setattr__(self, "extensions_model", inferred)

    def _validate_extension_model(self, model: builtins.type[BaseModel]) -> None:
        serialized_names = {
            field.serialization_alias or field.alias or name
            for name, field in model.model_fields.items()
        }
        overlap = _RESERVED_MEMBERS.intersection(serialized_names)
        if overlap:
            names = ", ".join(sorted(overlap))
            msg = f"extensions_model must not define reserved members: {names}"
            raise ErrorConfigurationError(msg)

    def _validate_headers(self) -> None:
        headers: object = self.headers
        openapi_headers: object = self.openapi_headers
        if (
            headers is not None
            and not isinstance(headers, Mapping)
            and not callable(headers)
        ):
            msg = "headers must be a mapping, callable, or None"
            raise ErrorConfigurationError(msg)
        definitions: dict[str, OpenAPIHeader] = {}
        if isinstance(headers, Mapping):
            frozen_headers = freeze_headers(headers, path="headers")
            object.__setattr__(self, "headers", frozen_headers)
            for name, value in frozen_headers.items():
                definitions[name] = freeze_json_mapping(
                    {"schema": {"type": "string", "const": value}},
                    path=f"headers.{name}",
                )

        if openapi_headers is not None:
            definitions = _document_headers(definitions, openapi_headers)
        if definitions:
            object.__setattr__(self, "openapi_headers", MappingProxyType(definitions))

    def _validate_documentation(self) -> None:
        description: object = self.description
        schema_name: object = self.schema_name
        example: object = self.example
        if description is not None and not isinstance(description, str):
            msg = "description must be a string or None"
            raise ErrorConfigurationError(msg)
        if schema_name is not None and (
            not isinstance(schema_name, str) or not schema_name.strip()
        ):
            msg = "schema_name must be a non-empty string or None"
            raise ErrorConfigurationError(msg)
        if example is not None:
            if not isinstance(example, Mapping):
                msg = "example must be a mapping or None"
                raise ErrorConfigurationError(msg)
            object.__setattr__(
                self,
                "example",
                freeze_json_mapping(example, path="example"),
            )


def _document_headers(
    inferred: Mapping[str, OpenAPIHeader], openapi_headers: object
) -> dict[str, OpenAPIHeader]:
    if not isinstance(openapi_headers, Mapping):
        msg = "openapi_headers must be a mapping or None"
        raise ErrorConfigurationError(msg)
    definitions = dict(inferred)
    for name, definition in openapi_headers.items():
        header_name = validate_header_name(name, path="openapi_headers")
        if not isinstance(definition, Mapping):
            msg = f"openapi_headers.{header_name} must be a mapping"
            raise ErrorConfigurationError(msg)
        for documented in [
            known for known in definitions if known.lower() == header_name.lower()
        ]:
            del definitions[documented]
        definitions[header_name] = freeze_json_mapping(
            definition, path=f"openapi_headers.{header_name}"
        )
    return definitions


def freeze_json_mapping[KeyT, ValueT](
    value: Mapping[KeyT, ValueT], *, path: str
) -> Mapping[str, JsonValue]:
    frozen: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            msg = f"{path} keys must be strings"
            raise ErrorConfigurationError(msg)
        frozen[key] = _freeze_json(item, path=f"{path}.{key}")
    return MappingProxyType(frozen)


def _freeze_json(value: object, *, path: str) -> JsonValue:
    match value:
        case None | bool() | int() | str():
            return value
        case float() if not math.isfinite(value):
            msg = f"{path} must contain only finite JSON numbers"
            raise ErrorConfigurationError(msg)
        case float():
            return value
        case list():
            items = tuple(
                _freeze_json(item, path=f"{path}[{index}]")
                for index, item in enumerate(value)
            )
            return cast(JsonValue, items)
        case Mapping():
            return cast(JsonValue, freeze_json_mapping(value, path=path))
    msg = f"{path} contains a non-JSON value of type {type(value).__name__}"
    raise ErrorConfigurationError(msg)


def _returned_model(renderer: Callable[..., object]) -> builtins.type[BaseModel] | None:
    target = renderer if inspect.isroutine(renderer) else type(renderer).__call__
    try:
        returned = get_type_hints(target).get("return")
    except (NameError, TypeError):
        return None
    if isinstance(returned, builtins.type) and issubclass(returned, BaseModel):
        return returned
    return None


def freeze_headers[KeyT, ValueT](
    value: Mapping[KeyT, ValueT], *, path: str
) -> Mapping[str, str]:
    frozen: dict[str, str] = {}
    for name, header_value in value.items():
        header_name = validate_header_name(name, path=path)
        if not isinstance(header_value, str):
            msg = f"{path}.{header_name} must be a string"
            raise ErrorConfigurationError(msg)
        frozen[header_name] = header_value
    return MappingProxyType(frozen)


def validate_header_name(name: object, *, path: str) -> str:
    if not isinstance(name, str) or _HEADER_NAME_PATTERN.fullmatch(name) is None:
        msg = f"{path} contains an invalid HTTP header name"
        raise ErrorConfigurationError(msg)
    if name.lower() in _FORBIDDEN_RESPONSE_HEADERS:
        msg = f"{path} must not define the managed response header {name!r}"
        raise ErrorConfigurationError(msg)
    return name


def _inferred_code(error: object) -> str:
    if not isinstance(error, type) or not issubclass(error, Exception):
        raise ErrorConfigurationError("error must be an Exception subclass")
    return to_snake(_EXCEPTION_SUFFIX.sub("", error.__name__))


@dataclass(frozen=True, slots=True)
class ErrorGroup:
    members: tuple[Error[Any], ...]


type ErrorDeclaration = Error[Any] | ErrorGroup


@dataclass(frozen=True, slots=True)
class _Category:
    status: int

    @overload
    def __call__[E: Exception](
        self,
        error: type[E],
        *,
        code: str | None = None,
        title: str | None = None,
        detail: Detail[E] = None,
        data: Data[E] = None,
        extensions: Extensions[E] = None,
        extensions_model: type[BaseModel] | None = None,
        headers: Headers[E] = None,
    ) -> Error[E]: ...

    @overload
    def __call__[E: Exception](
        self,
        error: type[E],
        second: type[E],
        /,
        *others: type[E],
        title: str | None = None,
        detail: Detail[E] = None,
        data: Data[E] = None,
        extensions: Extensions[E] = None,
        extensions_model: type[BaseModel] | None = None,
        headers: Headers[E] = None,
    ) -> ErrorGroup: ...

    def __call__[E: Exception](
        self,
        error: type[E],
        *others: type[E],
        code: str | None = None,
        title: str | None = None,
        detail: Detail[E] = None,
        data: Data[E] = None,
        extensions: Extensions[E] = None,
        extensions_model: type[BaseModel] | None = None,
        headers: Headers[E] = None,
    ) -> Error[E] | ErrorGroup:
        if others and code is not None:
            raise ErrorConfigurationError("A custom code requires a single exception")
        members = tuple(
            Error(
                error=cls,
                status=self.status,
                code=_inferred_code(cls) if code is None else code,
                title=title,
                detail=detail,
                data=data,
                extensions=extensions,
                extensions_model=extensions_model,
                headers=headers,
            )
            for cls in (error, *others)
        )
        return ErrorGroup(members) if others else members[0]


InvalidArgument = _Category(422)
Unauthenticated = _Category(401)
Forbidden = _Category(403)
NotFound = _Category(404)
Conflict = _Category(409)
RateLimited = _Category(429)
Unavailable = _Category(503)
