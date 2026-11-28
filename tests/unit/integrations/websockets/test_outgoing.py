import asyncio

from fastapi_canon.integrations.websockets.outgoing import OutgoingQueues
from fastapi_canon.integrations.websockets.protocol import RpcNotificationDefinition


async def test_response_precedes_ready_events_and_event_sources_take_turns():
    queues = OutgoingQueues(2)
    first = RpcNotificationDefinition("first", str)
    second = RpcNotificationDefinition("second", str)
    async with asyncio.timeout(1):
        await queues.put("first-1", first)
        await queues.put("first-2", first)
        await queues.put("second-1", second)
        await queues.put("reply")
        frames = []
        for _ in range(4):
            message = await queues.get()
            frames.append(message.text)
            message.task_done()
        await queues.join()
    assert frames == ["reply", "first-1", "second-1", "first-2"]
