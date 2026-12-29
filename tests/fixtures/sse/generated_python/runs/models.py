from __future__ import annotations

from enum import StrEnum

from tests.fixtures.sse.generated_python.models import (
    InternalServerProblem,
    RequestValidationProblem,
)


class RunUpdateType(StrEnum):
    RUN_FAILED = "run.failed"
    TOKEN_DELTA = "token.delta"


type RunsEndError = InternalServerProblem


type RunsEndErrorBody = RunsEndError


type RunsEventsError = RequestValidationProblem | InternalServerProblem


type RunsEventsErrorBody = RunsEventsError
