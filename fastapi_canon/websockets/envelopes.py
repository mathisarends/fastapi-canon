from __future__ import annotations

from typing import Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictInt,
    StrictStr,
    field_serializer,
    field_validator,
)

from fastapi_canon.error import Problem

from .adapter import adapter
from .errors import CallError, CallProblemError
from .request_metadata import (
    validate_request_metadata,
)

JSONRPC_VERSION: Literal["2.0"] = "2.0"

type RequestId = str | int | None


class WireSchema(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="forbid", frozen=True, serialize_by_alias=True
    )


class RequestEnvelope(WireSchema):
    jsonrpc: Literal["2.0"]
    id: StrictStr | StrictInt | None = None
    method: str
    # smelt: ignore-next[pydantic/mutable-field-in-frozen-model] -- one call owns it
    # smelt: ignore-next[typing/untyped-dict-field] -- each method owns its keys
    params: dict[str, Any] | list[Any] = Field(default_factory=dict)
    # smelt: ignore-next[pydantic/mutable-field-in-frozen-model] -- a validated copy
    meta: dict[str, str] | None = None

    @field_validator("meta", mode="before")
    @classmethod
    def _metadata(cls, value: object) -> dict[str, str]:
        return validate_request_metadata(value)

    @property
    def expects_response(self) -> bool:
        return "id" in self.model_fields_set


class CallErrorData(WireSchema):
    code: int
    message: str
    data: CallErrorPayload | CallProblemPayload


class CallProblemPayload(WireSchema):
    problem: Problem

    @field_serializer("problem")
    # smelt: ignore-next[typing/untyped-dict-return] -- open problem extensions
    def _serialize_problem(self, problem: Problem) -> dict[str, Any]:
        return problem.as_dict()


class CallErrorPayload(WireSchema):
    code: str
    details: Any = None


class CallSuccess(WireSchema):
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION
    id: RequestId
    result: Any
    _result_annotation: Any = PrivateAttr(default=None)

    @classmethod
    def with_result_annotation(
        cls,
        request_id: RequestId,
        result: Any,
        annotation: Any,
    ) -> Self:
        response = cls(id=request_id, result=result)
        response._result_annotation = annotation
        return response

    @field_serializer("result")
    def _serialize_result(self, result: Any, info: Any) -> Any:
        if self._result_annotation is None:
            return result
        return adapter(self._result_annotation).dump_python(
            result,
            mode=info.mode,
            by_alias=True,
        )


class CallFailure(WireSchema):
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION
    id: RequestId
    error: CallErrorData

    @property
    def code(self) -> str:
        data = self.error.data
        return data.problem.code if isinstance(data, CallProblemPayload) else data.code

    @classmethod
    def from_error(cls, request_id: RequestId, error: CallError) -> Self:
        payload: CallErrorPayload | CallProblemPayload
        if isinstance(error, CallProblemError):
            payload = CallProblemPayload(problem=error.problem)
        else:
            payload = CallErrorPayload(code=error.code, details=error.details)
        return cls(
            id=request_id,
            error=CallErrorData(
                code=int(error.numeric_code), message=error.message, data=payload
            ),
        )


class NotificationEnvelope(WireSchema):
    jsonrpc: Literal["2.0"] = JSONRPC_VERSION
    method: str
    params: Any
    _payload_annotation: Any = PrivateAttr(default=None)

    @classmethod
    def with_payload_annotation(
        cls,
        method: str,
        payload: Any,
        annotation: Any,
    ) -> Self:
        notification = cls(method=method, params=payload)
        notification._payload_annotation = annotation
        return notification

    @field_serializer("params")
    def _serialize_params(self, params: Any, info: Any) -> Any:
        if self._payload_annotation is None:
            return params
        return adapter(self._payload_annotation).dump_python(
            params,
            mode=info.mode,
            by_alias=True,
        )
