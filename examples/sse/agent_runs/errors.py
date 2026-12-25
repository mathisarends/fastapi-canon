import sys
from typing import cast

from examples.sse.agent_runs.generated_python import (
    Client,
    EventStreamParseError,
    HttpError,
    Problem,
    ProblemError,
    TransportError,
)
from examples.sse.agent_runs.generated_python.models import (
    RequestValidationProblem,
    StreamRunEventsErrorBody,
)


async def consume_with_errors(client: Client, run_id: str) -> None:
    try:
        async for event in client.agent_runs.stream_run_events(run_id=run_id):
            if event.type == "run.failed":
                print(event.message)
            else:
                print(event)
    except ProblemError:
        problem = cast(
            ProblemError[Problem | StreamRunEventsErrorBody], sys.exception()
        ).problem
        if isinstance(problem, RequestValidationProblem):
            print(
                "Invalid stream parameters", [issue.message for issue in problem.issues]
            )
            return
        print("Request failed", problem.code, problem.title)
        raise
    except HttpError as error:
        # Responses that are not problem details, for example from a proxy.
        print("Unexpected HTTP response", error.status, error.details)
        raise
    except EventStreamParseError as error:
        print("Invalid event data", error.operation_id, error.category)
        raise
    except TransportError as error:
        print("Stream transport failed", str(error))
        raise
