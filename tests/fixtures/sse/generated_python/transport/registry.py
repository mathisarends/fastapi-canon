from tests.fixtures.sse.generated_python.errors import (
    InternalServerError,
    RequestValidationError,
)

from .problem import ProblemTypes

PROBLEMS = ProblemTypes(
    {
        InternalServerError.problem_type: (
            InternalServerError,
            InternalServerError.problem_adapter,
        ),
        RequestValidationError.problem_type: (
            RequestValidationError,
            RequestValidationError.problem_adapter,
        ),
    }
)
