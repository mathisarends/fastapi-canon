from pydantic import TypeAdapter

from .models import InternalServerProblem, RequestValidationProblem
from .transport.problem import ProblemError


class InternalServerError(ProblemError[InternalServerProblem]):
    problem_type = "urn:fastapi-canon:problem/internal_error"
    problem_adapter = TypeAdapter(InternalServerProblem)


class RequestValidationError(ProblemError[RequestValidationProblem]):
    problem_type = "urn:fastapi-canon:problem/validation_error"
    problem_adapter = TypeAdapter(RequestValidationProblem)


StreamPromptErrors = ()
StreamRunEventsErrors = ()
