from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from pydantic import BaseModel, ValidationError
from pydantic_core import InitErrorDetails

from fastapi_canon.routing import GateValues

from .access import authorize, with_gate_values
from .adapter import adapter
from .connection import Connection
from .dependencies import (
    EmptyResolver,
    RpcResolver,
    call_scope,
)
from .envelopes import RpcRequestEnvelope
from .errors import (
    ProtocolDefinitionError,
    RpcInvalidParamsError,
    RpcInvalidRequestError,
)
from .protocol import (
    RpcMethodDefinition,
    RpcProtocol,
    RpcSubscriptionDefinition,
)

type _Operation = RpcMethodDefinition | RpcSubscriptionDefinition


@dataclass(frozen=True, slots=True)
class RpcInvocation:
    request: RpcRequestEnvelope
    method: RpcMethodDefinition
    params: BaseModel | None


class RpcDispatcher:
    def __init__(
        self,
        protocol: RpcProtocol,
        *,
        resolver: RpcResolver | None = None,
    ) -> None:
        self._protocol = protocol
        self._resolver = resolver if resolver is not None else EmptyResolver()
        _assert_executable(protocol)

    def parse_request(
        self,
        raw_request: object,
        *,
        envelope: RpcRequestEnvelope | None = None,
    ) -> RpcInvocation:
        if envelope is not None:
            request = envelope
        else:
            try:
                request = RpcRequestEnvelope.model_validate(raw_request)
            except ValidationError as error:
                raise RpcInvalidRequestError() from error
        method = self._protocol.method(request.method)
        return RpcInvocation(
            request=request,
            method=method,
            params=(
                method.params_default()
                if method.params_default is not None
                and "params" not in request.model_fields_set
                else _validated_params(method, request.params)
            ),
        )

    async def execute(self, invocation: RpcInvocation) -> Any:
        method = invocation.method
        function = method.function
        if function is None:
            raise ProtocolDefinitionError(f"RPC method {method.name} is not executable")

        async with call_scope(self._resolver) as resolver:
            operation = await admit_operation(method, invocation.params, resolver)
            arguments = await operation.arguments(resolver)
            result = await function(**arguments)
            return adapter(method.result).validate_python(result, from_attributes=True)


@dataclass(frozen=True, slots=True)
class AdmittedOperation:
    definition: _Operation
    # smelt: ignore-next[typing/untyped-dict-field] -- validated handler arguments
    inputs: Mapping[str, object]
    gate_values: GateValues

    # smelt: ignore-next[typing/untyped-dict-return] -- keyword arguments of the handler
    async def arguments(self, resolver: RpcResolver) -> dict[str, Any]:
        resolver = with_gate_values(resolver, self.gate_values)
        arguments: dict[str, Any] = dict(self.inputs)
        for parameter in self.definition.injected_parameters:
            arguments[parameter.name] = await resolver.resolve(parameter.dependency)
        return arguments


async def admit_operation(
    definition: _Operation, params: BaseModel | None, resolver: RpcResolver
) -> AdmittedOperation:
    inputs: dict[str, object] = {}
    if params is not None:
        if definition.params_parameter is not None:
            inputs[definition.params_parameter] = params
        elif definition.params_fields:
            for name in definition.params_fields:
                inputs[name] = getattr(params, name)
        else:
            raise ProtocolDefinitionError(
                f"RPC operation {definition.name} has no params parameter"
            )
    if definition.path_model is not None:
        connection = await resolver.resolve(Connection)
        try:
            values = definition.path_model.model_validate(dict(connection.path_params))
        except ValidationError as error:
            raise ProtocolDefinitionError(
                f"RPC operation {definition.name} received invalid path values"
            ) from error
        for name in definition.path_parameters:
            inputs[name] = getattr(values, name)
    gate_values = await authorize(definition.gates, inputs, resolver)
    return AdmittedOperation(definition, inputs, gate_values)


def _validated_params(
    method: RpcMethodDefinition,
    raw_params: dict[str, Any] | list[Any],
) -> BaseModel | None:
    if isinstance(raw_params, list):
        raise RpcInvalidParamsError(message="RPC methods require named params")
    if method.params is None:
        if raw_params:
            raise RpcInvalidParamsError(
                _unexpected_params_error(method, sorted(raw_params))
            )
        return None
    try:
        validated = adapter(method.params).validate_python(raw_params)
        if (
            method.params_origin is not None
            and type(validated) is not method.params_origin
        ):
            return method.params_origin.model_validate(
                validated.model_dump(by_alias=False), by_name=True
            )
    except ValidationError as error:
        raise RpcInvalidParamsError(error) from error
    return cast(BaseModel, validated)


def _unexpected_params_error(
    method: RpcMethodDefinition,
    names: list[str],
) -> ValidationError:
    line_errors: list[InitErrorDetails] = [
        {
            "type": "extra_forbidden",
            "loc": (name,),
            "input": None,
        }
        for name in names
    ]
    return ValidationError.from_exception_data(method.name, line_errors)


def _assert_executable(protocol: RpcProtocol) -> None:
    missing = sorted(
        method.name for method in protocol.methods if method.function is None
    )
    if missing:
        raise ProtocolDefinitionError(
            f"RPC protocol has no functions for methods: {missing}"
        )
