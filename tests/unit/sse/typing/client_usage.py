"""Intentional type errors asserted by test_python_typing.py."""

from typing import assert_never

from examples.sse.agent_runs.generated_python import Client, RunEventType


async def valid_usage(client: Client) -> None:
    async for event in client.agent_runs.stream_run_events(run_id="demo"):
        match event.type:
            case RunEventType.RUN_STARTED | RunEventType.RUN_COMPLETED:
                print(event.run_id)
            case RunEventType.TOKEN_DELTA:
                print(event.text)
            case RunEventType.RUN_FAILED:
                print(event.message)
            case _:
                assert_never(event)


async def invalid_usage(client: Client) -> None:
    client.agent_runs.stream_run_events()  # pyright: ignore[reportCallIssue]  # run_id is required
    client.agent_runs.stream_run_events(run_id=1)  # pyright: ignore[reportArgumentType]  # run_id is a string
    client.agent_runs.stream_prompt(run_id="x")  # pyright: ignore[reportCallIssue]  # the request body is required
    async for event in client.agent_runs.stream_run_events(run_id="demo"):
        if event.type == RunEventType.TOKEN_DELTA:
            print(event.run_id)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]  # token events have no run_id
