"""Intentional type errors asserted by test_python_typing.py."""

from typing import assert_never, assert_type

from tests.fixtures.sse.agent_runs.generated_python import Client, RunEventType
from tests.fixtures.sse.generated_python import Client as FixtureClient, Event
from tests.fixtures.sse.generated_python.runs import RunFailed, RunUpdate, TokenDelta


async def valid_usage(client: Client) -> None:
    async for event in client.stream_run_events(run_id="demo"):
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
    client.stream_run_events()  # pyright: ignore[reportCallIssue]  # run_id is required
    client.stream_run_events(run_id=1)  # pyright: ignore[reportArgumentType]  # run_id is a string
    client.stream_prompt(run_id="x")  # pyright: ignore[reportCallIssue]  # the request body is required
    async for event in client.stream_run_events(run_id="demo"):
        if event.type == RunEventType.TOKEN_DELTA:
            print(event.run_id)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownArgumentType]  # token events have no run_id


async def typed_frames(client: FixtureClient) -> None:
    async for frame in client.runs.events():
        assert_type(frame, Event[RunUpdate])
        assert_type(frame.id, str | None)
        assert_type(frame.event, str | None)
        if isinstance(frame.data, TokenDelta):
            assert_type(frame.data.token_text, str)
        else:
            assert_type(frame.data, RunFailed)
            assert_type(frame.data.reason, str)
