import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
)


class Problem(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)
    type: StrictStr
    title: StrictStr
    code: StrictStr
    status: StrictInt | None = None
    detail: StrictStr | None = None
    instance: StrictStr | None = None


class ValidationIssue(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    path: list[StrictStr | StrictInt]
    code: StrictStr
    message: StrictStr
    limit: StrictInt | StrictFloat | None = None
    exclusive: StrictBool | None = None


_ISSUES: TypeAdapter[list[ValidationIssue]] = TypeAdapter(list[ValidationIssue])


def close_error_code(reason: str, fallback: str) -> str:
    return reason if re.fullmatch(r"[a-z][a-z0-9_]{2,}", reason) else fallback


class ApiError(Exception):
    code: str = "api_error"
    renewal: Literal["declined", "rejected", "renewed", "failed"] | None = None

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        issues: object = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.status = status
        self.issues: list[ValidationIssue] = []
        if self.code == "validation_error" and issues is not None:
            try:
                self.issues = _ISSUES.validate_python(issues, strict=True)
            except ValidationError:
                # The original failure and its untrusted extension remain available.
                self.issues = []


class ProblemError[P: BaseModel](ApiError):
    def __init__(self, problem: P, *, numeric_code: int | None = None) -> None:
        self.problem = problem
        self.numeric_code = numeric_code
        super().__init__(
            str(
                getattr(problem, "detail", None)
                or getattr(problem, "title", "API problem")
            ),
            code=getattr(problem, "code", None),
            status=getattr(problem, "status", None),
            issues=getattr(problem, "issues", None),
        )


class TransportError(ApiError):
    code = "transport_error"


class ProtocolError(ApiError):
    code = "protocol_error"


class HttpError(ApiError):
    def __init__(self, response: Any, details: Any = None) -> None:
        status = response.status_code
        self.response = response
        self.details = details
        super().__init__(f"HTTP {status}", status=status, code=f"http_{status}")


type _Binding = tuple[type[ProblemError[Any]], TypeAdapter[Any]]


class ProblemTypes:
    def __init__(self, bindings: Mapping[str, _Binding]) -> None:
        self._bindings = bindings

    def http(
        self,
        response: Any,
        details: Any,
        *,
        adapters: Mapping[str, TypeAdapter[Any]] | None = None,
    ) -> ApiError:
        media = response.headers.get("content-type", "").partition(";")[0]
        if media.strip().lower() != "application/problem+json":
            return HttpError(response, details)
        status = response.status_code
        try:
            problem = parse_problem(details)
            if problem.status is None:
                details = {**details, "status": status}
                problem = parse_problem(details)
            if problem.status != status:
                raise ProtocolError("Problem status differs from HTTP response")
            uri = problem_uri(problem)
            binding = self._bindings.get(uri)
            if binding is not None:
                error, adapter = binding
                return error(adapter.validate_python(details))
            if adapters and (decoder := adapters.get(uri)):
                return ProblemError(decoder.validate_python(details))
            return ProblemError(problem)
        except (ValueError, ProtocolError) as exc:
            raise ProtocolError("Invalid HTTP problem response", status=status) from exc

    def embedded(self, uri: str, payload: BaseModel) -> ProblemError[Any]:
        binding = self._bindings.get(uri)
        return ProblemError(payload) if binding is None else binding[0](payload)


PROBLEMS = ProblemTypes({})


def problem_uri(problem: Problem) -> str:
    if problem.type == "about:blank":
        return f"about:blank#{problem.code}"
    return problem.type


def parse_problem(value: Any, *, embedded: bool = False) -> Problem:
    problem = Problem.model_validate(value)
    if isinstance(value, dict) and any(
        key in value and value[key] is None for key in ("status", "detail", "instance")
    ):
        raise ProtocolError("Absent standard problem members must be omitted")
    if embedded and isinstance(value, dict) and "status" in value:
        raise ProtocolError("An embedded problem must omit HTTP status")
    if problem.status is not None and not 100 <= problem.status <= 599:
        raise ProtocolError("Invalid HTTP problem status")
    return problem
