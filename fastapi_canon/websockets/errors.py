from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from enum import IntEnum
from functools import cache
from types import MappingProxyType
from typing import Any, ClassVar, cast, get_type_hints

from pydantic import BaseModel, ConfigDict, ValidationError

from fastapi_canon.error import (
    Error,
    ErrorConfigurationError,
    ErrorRegistry,
    Problem,
    resolved_registry,
)
from fastapi_canon.error.catalog import problem_for
from fastapi_canon.error.contracts import DEFAULT_TYPE_BASE
from fastapi_canon.errors import CanonError

from .connection import (
    RpcReject,
    RpcRejection,
    RpcRejectionMapper,
)


def _error_code(name: str) -> str:
    name = name.lstrip("_").removesuffix("RpcError").removesuffix("Error")
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


class RpcErrorCode(IntEnum):
    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    SERVER_ERROR = -32000
    REQUEST_CANCELLED = -32800


class ProtocolDefinitionError(ErrorConfigurationError):
    pass


class RpcLookupError(CanonError, LookupError):
    pass


class RequestMetadataError(CanonError, ValueError):
    pass


class RpcValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    loc: list[str | int]
    message: str
    type: str


class RpcMethodNotFound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str


class RpcInvalidParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[RpcValidationIssue]


class RpcError(CanonError):
    code: ClassVar[str]
    message: str
    details: Any
    rpc_code: ClassVar[int] = RpcErrorCode.SERVER_ERROR
    details_type: ClassVar[type[BaseModel] | None] = None
    _builtin: ClassVar[bool] = False
    problem: Problem | None = None

    def __init__(
        self,
        details: BaseModel | None = None,
        /,
        *,
        message: str | None = None,
        **fields: Any,
    ) -> None:
        self.details = _error_details(type(self), details, fields)
        self.message = message if message is not None else type(self).message
        super().__init__(self.message)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        code = cls.__dict__.get("code", _error_code(cls.__name__))
        if not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]*", code) is None:
            raise ProtocolDefinitionError(f"Invalid RPC error code: {code!r}")
        rpc_code = cls.__dict__.get("rpc_code", RpcErrorCode.SERVER_ERROR)
        if not isinstance(rpc_code, int):
            raise ProtocolDefinitionError("RPC error rpc_code must be an integer")
        standard = {-32700, -32600, -32601, -32602, -32603}
        if int(rpc_code) in standard and not cls.__dict__.get("_builtin", False):
            raise ProtocolDefinitionError(
                "Reserved JSON-RPC codes are only for built-in errors"
            )
        if -32768 <= int(rpc_code) < -32099 and not cls.__dict__.get("_builtin", False):
            raise ProtocolDefinitionError(f"RPC error code {rpc_code} is reserved")
        details_type = cls.__dict__.get("details_type", None)
        annotation = inspect.get_annotations(cls, eval_str=True).get("details")
        if annotation is not None:
            with suppress(NameError, TypeError):
                annotation = get_type_hints(cls).get("details", annotation)
            if not isinstance(annotation, type) or not issubclass(
                annotation, BaseModel
            ):
                raise ProtocolDefinitionError(
                    "RPC error details must be a Pydantic model"
                )
            details_type = annotation
        elif "details_type" not in cls.__dict__:
            details_type = getattr(cls, "details_type", None)
        cls.code = code
        cls.message = cls.__dict__.get("message", code.replace("_", " ").capitalize())
        cls.rpc_code = int(rpc_code)
        cls.details_type = details_type

    @property
    def is_builtin(self) -> bool:
        return self._builtin


class RpcParseError(RpcError):
    _builtin = True
    code = "parse_error"
    rpc_code = RpcErrorCode.PARSE_ERROR


class RpcInvalidRequestError(RpcError):
    _builtin = True
    code = "invalid_request"
    rpc_code = RpcErrorCode.INVALID_REQUEST


class RpcMethodNotFoundError(RpcError):
    _builtin = True
    code = "method_not_found"
    rpc_code = RpcErrorCode.METHOD_NOT_FOUND
    details: RpcMethodNotFound

    def __init__(self, name: str) -> None:
        super().__init__(method=name)
        self.name = name


class RpcInvalidParamsError(RpcError):
    _builtin = True
    code = "invalid_params"
    rpc_code = RpcErrorCode.INVALID_PARAMS
    details: RpcInvalidParams

    def __init__(self, error: ValidationError | None = None, **fields: Any) -> None:
        if error is not None:
            converted = type(self).from_validation_error(error)
            self.details = converted.details
            self.message = converted.message
            Exception.__init__(self, self.message)
            return
        fields.setdefault("issues", [])
        super().__init__(**fields)

    @classmethod
    def from_validation_error(cls, error: ValidationError) -> RpcInvalidParamsError:
        issues = [
            RpcValidationIssue(
                loc=list(issue["loc"]), message=issue["msg"], type=issue["type"]
            )
            for issue in error.errors(include_url=False)
        ]
        first = issues[0]
        location = ".".join(str(part) for part in ("params", *first.loc))
        return cls(
            issues=issues, message=f"Invalid params at {location}: {first.message}"
        )


class RpcInternalError(RpcError):
    _builtin = True
    code = "internal_error"
    rpc_code = RpcErrorCode.INTERNAL_ERROR


class RpcRequestTimeoutError(RpcError):
    _builtin = True
    code = "request_timeout"


class RpcRequestCancelledError(RpcError):
    _builtin = True
    code = "request_cancelled"
    rpc_code = RpcErrorCode.REQUEST_CANCELLED


class RpcServerShuttingDownError(RpcError):
    _builtin = True
    code = "server_shutting_down"


def error_message(code: str | int) -> str:
    if isinstance(code, str):
        return code.replace("_", " ").capitalize()
    try:
        return RpcErrorCode(code).name.replace("_", " ").capitalize()
    except ValueError:
        return f"Error {int(code)}"


def declared_error(error: Any, registry: ErrorRegistry | None = None) -> type[RpcError]:
    match error:
        case Error():
            if registry is None or not registry.contains(error):
                raise ProtocolDefinitionError(
                    "Canonical raises must belong to the namespace's declared errors"
                )
            return _canon_binding(error, registry).error_type
        case RpcErrorBinding():
            return error.error_type
    if not (isinstance(error, type) and issubclass(error, RpcError)):
        raise ProtocolDefinitionError(
            f"Declared RPC error must be an RpcError subclass: {error!r}"
        )
    if error is RpcError or getattr(error, "_builtin", False):
        raise ProtocolDefinitionError(
            "Built-in RPC errors are implicit and cannot be declared"
        )
    return error


def _error_details(
    error_type: type[RpcError], details: BaseModel | None, fields: dict[str, Any]
) -> BaseModel | None:
    if error_type is RpcError:
        raise TypeError("RpcError cannot be instantiated directly")
    details_type = error_type.details_type
    if details_type is None:
        _reject_details(error_type, details, fields)
        return None
    if details is not None and fields:
        raise TypeError("Pass either a details instance or fields, not both")
    if details is None and not fields:
        raise TypeError(f"{error_type.__name__} requires details")
    if details is None:
        return details_type(**fields)
    if not isinstance(details, details_type):
        raise TypeError(f"details must be {details_type.__name__}")
    return details


def _reject_details(
    error_type: type[RpcError], details: object, fields: dict[str, Any]
) -> None:
    if details is None and not fields:
        return
    suggestion = (
        "; did you mean to pass message=...?" if isinstance(details, str) else ""
    )
    raise TypeError(f"{error_type.__name__} does not accept details{suggestion}")


class RpcErrorBinding[ExceptionT: Exception]:
    __slots__ = ("_details", "_message", "error_type", "exception", "rejection")

    def __init__(
        self,
        exception: type[ExceptionT],
        /,
        *,
        code: str | None = None,
        message: str | Callable[[ExceptionT], str] | None = None,
        details: type[BaseModel] | Callable[[ExceptionT], BaseModel] | None = None,
        rpc_code: int = RpcErrorCode.SERVER_ERROR,
        rejection: RpcRejection | None = None,
    ) -> None:
        _check_binding(exception, message, rejection)
        namespace: dict[str, Any] = {
            "__module__": exception.__module__,
            "__canon_contract__": self,
            "code": _error_code(exception.__name__) if code is None else code,
            "rpc_code": rpc_code,
            "details_type": _binding_details_type(details, exception),
        }
        self.exception: type[ExceptionT] = exception
        self.rejection: RpcRejection | None = rejection
        self.error_type: type[RpcError] = _binding_error_type(namespace, message)
        self._message = message
        self._details = details

    def __repr__(self) -> str:
        return f"RpcErrorBinding({self.exception.__name__}, code={self.code!r})"

    @property
    def code(self) -> str:
        return self.error_type.code

    @property
    def static_message(self) -> str | None:
        return None if callable(self._message) else self.error_type.message

    def check(self, error: ExceptionT) -> None:
        self.to_error(error)

    def to_error(self, error: ExceptionT) -> RpcError:
        if not isinstance(error, self.exception):
            raise TypeError(
                f"Expected {self.exception.__name__}, got {type(error).__name__}"
            )
        data: BaseModel | None
        details = self._details
        if isinstance(details, type) and issubclass(details, BaseModel):
            data = details.model_validate(
                error, from_attributes=True, by_name=True, by_alias=False
            )
        else:
            data = (
                None
                if details is None
                else cast(Callable[[ExceptionT], BaseModel], details)(error)
            )
        return self.error_type(data, message=self.message_for(error))

    def reject(self, error: ExceptionT) -> RpcReject | None:
        if self.rejection is None:
            return None
        return RpcReject(self.rejection, self.message_for(error))

    def message_for(self, error: ExceptionT) -> str:
        if callable(self._message):
            message = self._message(error)
            if not isinstance(message, str):
                raise TypeError("RPC error binding message must return a string")
            return message
        return self.error_type.message


type RpcErrorMapper = Callable[[Exception], RpcError | None]

type RpcErrorDeclaration = type[RpcError] | RpcErrorBinding[Any] | Error[Any]

type RpcRejectionDeclaration = RpcErrorBinding[Any] | Error[Any]


class CanonBinding(RpcErrorBinding[Exception]):
    __slots__ = ("definition", "registry")

    def __init__(self, definition: Error[Any], registry: ErrorRegistry) -> None:
        super().__init__(
            definition.exception, code=definition.code, message=definition.title
        )
        self.definition = definition
        self.registry = registry

    def to_error(self, error: Exception) -> RpcError:
        registry = resolved_registry(self.registry)
        if registry.resolve(error) is not self.definition:
            raise ErrorConfigurationError(
                "RPC operation did not declare the resolved problem type"
            )
        mapped = self.error_type()
        mapped.problem = problem_for(registry, error)
        if mapped.problem is None:
            raise ProtocolDefinitionError(
                "Canonical RPC error is absent from the catalog"
            )
        return mapped


def declaration_of(error: type[RpcError]) -> type[RpcError] | Error[Any]:
    binding = contract_of(error)
    return binding.definition if isinstance(binding, CanonBinding) else error


def contract_of(error: type[RpcError]) -> RpcErrorBinding[Any] | None:
    return error.__dict__.get("__canon_contract__")


def merge_error_declarations(
    inherited: tuple[type[RpcError], ...],
    raises: Iterable[RpcErrorDeclaration],
    *,
    owner: str,
    registry: ErrorRegistry | None = None,
) -> tuple[type[RpcError], ...]:
    local = error_declarations(raises, owner=owner, registry=registry)
    overridden = {
        binding.exception
        for error in local
        if (binding := contract_of(error)) is not None
    }
    return tuple(
        dict.fromkeys(
            (
                *(
                    error
                    for error in inherited
                    if (binding := contract_of(error)) is None
                    or binding.exception not in overridden
                ),
                *local,
            )
        )
    )


def error_declarations(
    raises: Iterable[RpcErrorDeclaration],
    *,
    owner: str,
    registry: ErrorRegistry | None = None,
) -> tuple[type[RpcError], ...]:
    try:
        errors = tuple(
            dict.fromkeys(declared_error(error, registry) for error in raises)
        )
    except ProtocolDefinitionError as error:
        raise ProtocolDefinitionError(f"{owner}: {error}") from error
    bind_contracts(
        (binding for error in errors if (binding := contract_of(error)) is not None),
        owner=owner,
    )
    return errors


def contract_for(
    error: Exception, contracts: Mapping[type[Exception], RpcErrorBinding[Any]]
) -> RpcErrorBinding[Any] | None:
    return next(
        (contracts[cls] for cls in type(error).__mro__ if cls in contracts), None
    )


def rejecting_contracts(
    rejects: Iterable[object], owner: str
) -> tuple[RpcErrorBinding[Any], ...]:
    contracts: list[RpcErrorBinding[Any]] = []
    for declared in dict.fromkeys(rejects):
        contract = (
            _rejection_binding(declared, owner)
            if isinstance(declared, Error)
            else declared
        )
        if not isinstance(contract, RpcErrorBinding) or contract.rejection is None:
            raise ProtocolDefinitionError(
                f"{owner} rejects= takes Error values or RpcErrorBinding values "
                f"with a rejection, got {contract!r}"
            )
        contracts.append(contract)
    bind_contracts(contracts, owner=owner)
    return tuple(contracts)


def contract_rejections(
    contracts: Iterable[RpcErrorBinding[Any]],
) -> RpcRejectionMapper | None:
    bound = bind_contracts(contracts)
    if not bound:
        return None

    def reject(error: Exception) -> RpcReject | None:
        contract = contract_for(error, bound)
        return None if contract is None else contract.reject(error)

    return reject


def bind_contracts(
    contracts: Iterable[RpcErrorBinding[Any]],
    *,
    owner: str = "RPC error bindings",
) -> dict[type[Exception], RpcErrorBinding[Any]]:
    bound: dict[type[Exception], RpcErrorBinding[Any]] = {}
    for contract in contracts:
        previous = bound.setdefault(contract.exception, contract)
        if previous is not contract:
            raise ProtocolDefinitionError(
                f"{owner}: {contract.exception.__name__} is bound to RPC error "
                "bindings "
                f"{previous.code!r} and {contract.code!r}"
            )
    return bound


STATUS_REJECTIONS = MappingProxyType(
    {
        401: RpcRejection.UNAUTHORIZED,
        403: RpcRejection.FORBIDDEN,
        404: RpcRejection.NOT_FOUND,
        503: RpcRejection.UNAVAILABLE,
    }
)


def _rejection_binding(error: Error[Any], owner: str) -> RpcErrorBinding[Any]:
    rejection = STATUS_REJECTIONS.get(error.status)
    if rejection is None:
        raise ProtocolDefinitionError(
            f"{owner}: Error {error.code!r} has status {error.status}, which names "
            "no RpcRejection; declare RpcErrorBinding(..., rejection=...) instead"
        )
    return _status_binding(error, rejection)


@cache
def _status_binding(error: Error[Any], rejection: RpcRejection) -> RpcErrorBinding[Any]:
    return RpcErrorBinding(
        error.exception, code=error.code, message=error.title, rejection=rejection
    )


def _check_binding(exception: object, message: object, rejection: object) -> None:
    if (
        not isinstance(exception, type)
        or not issubclass(exception, Exception)
        or issubclass(exception, RpcError)
    ):
        raise ProtocolDefinitionError(
            "RpcErrorBinding binds an Exception subclass that is not an "
            f"RpcError, got {exception!r}"
        )
    if message is not None and not isinstance(message, str) and not callable(message):
        raise ProtocolDefinitionError(
            "RPC error binding message must be a string or callable"
        )
    if rejection is not None and not isinstance(rejection, RpcRejection):
        raise ProtocolDefinitionError(
            "RPC error binding rejection must be an RpcRejection"
        )


def _binding_error_type(namespace: dict[str, Any], message: object) -> type[RpcError]:
    name = "".join(part.capitalize() for part in namespace["code"].split("_"))
    namespace["__qualname__"] = f"{name}RpcError"
    if isinstance(message, str):
        namespace["message"] = message
    return type(f"{name}RpcError", (RpcError,), namespace)


def _binding_details_type(
    details: object, exception: type[Exception]
) -> type[BaseModel] | None:
    details_type = _details_type(details, exception)
    if not isinstance(details, type) or details_type is None:
        return details_type
    try:
        _check_details_fields(exception, details_type)
    except (NameError, TypeError, ValueError) as error:
        raise ProtocolDefinitionError(
            f"RPC error binding {exception.__name__}: cannot inspect "
            f"details fields of {details_type.__name__}: {error}"
        ) from error
    return details_type


def _check_details_fields(exception: type[Exception], details: type[BaseModel]) -> None:
    attributes: set[str] = set()
    for cls in exception.__mro__:
        attributes.update(getattr(cls, "__annotations__", {}))
        attributes.update(vars(cls))
    with suppress(TypeError, ValueError):
        attributes.update(
            name
            for name, parameter in inspect.signature(
                exception.__init__
            ).parameters.items()
            if name != "self"
            and parameter.kind
            not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        )
    missing = [
        name
        for name, field in details.model_fields.items()
        if field.is_required() and name not in attributes
    ]
    if missing:
        raise ProtocolDefinitionError(
            f"RPC error binding details {details.__name__} fields {missing!r} "
            f"are absent from {exception.__name__} annotations and init parameters; "
            "use an annotated details function for custom mappings"
        )


def _details_type(
    details: object, exception: type[Exception]
) -> type[BaseModel] | None:
    if details is None:
        return None
    if isinstance(details, type) and issubclass(details, BaseModel):
        if issubclass(details, BaseModel):
            return details
    elif callable(details):
        try:
            returned = get_type_hints(details).get("return")
        except (NameError, TypeError, ValueError, SyntaxError) as error:
            raise ProtocolDefinitionError(
                f"RPC error binding {exception.__name__}: cannot resolve "
                f"details annotations: {error}"
            ) from error
        if isinstance(returned, type) and issubclass(returned, BaseModel):
            return returned
    raise ProtocolDefinitionError(
        f"RPC error binding {exception.__name__} details must be a Pydantic model "
        "or a function "
        f"annotated to return one, got {details!r}"
    )


@cache
def _canon_binding(error: Error[Any], registry: ErrorRegistry) -> CanonBinding:
    if registry.type_uri_for(error) is None:
        registry = ErrorRegistry.merge(registry, type_base=DEFAULT_TYPE_BASE)
    return CanonBinding(error, registry)
