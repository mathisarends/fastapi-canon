from typing import Any

from pydantic import TypeAdapter, ValidationError

from .internal import ProblemError, ProtocolError, WebSocketRemoteError, parse_problem

_PROBLEM_TYPES: dict[str, tuple[type[ProblemError[Any]], TypeAdapter[Any]]] = {}


def error_from_response(
    numeric_code: int,
    code: str,
    message: str,
    details: Any = None,
    problem: Any = None,
) -> WebSocketRemoteError | ProblemError[Any]:
    if problem is None:
        return WebSocketRemoteError(numeric_code, code, message, details)
    try:
        parsed = parse_problem(problem, embedded=True)
        binding = _PROBLEM_TYPES.get(parsed.type)
        if binding is None:
            return ProblemError(parsed, numeric_code=numeric_code)
        problem_type, problem_adapter = binding
        return problem_type(
            problem_adapter.validate_python(problem), numeric_code=numeric_code
        )
    except ValidationError as exc:
        raise ProtocolError("Invalid WebSocket problem") from exc
