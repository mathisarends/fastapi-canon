from collections.abc import Awaitable, Callable

from automation_client.transport.contracts import (
    Task,
    TaskList,
    TasksCreateParams,
    TasksDeleteParams,
    TaskUpdated,
)
from automation_client.transport.websocket.internal import (
    WebSocketClientCore,
    WebSocketStream,
)
from automation_client.transport.websocket.routes import (
    TASKS_CREATE,
    TASKS_DELETE,
    TASKS_LIST,
    TASKS_UPDATED,
)


class Tasks:
    def __init__(self, core: WebSocketClientCore) -> None:
        self._core = core

    async def list(self) -> TaskList:
        """List all tasks."""
        return await self._core.request(
            TASKS_LIST,
        )

    async def create(
        self,
        *,
        title: str,
    ) -> Task:
        """Create a task."""
        values: dict[str, object] = {}
        values["title"] = title
        params = TasksCreateParams.model_validate(values)
        return await self._core.request(
            TASKS_CREATE,
            params=params,
        )

    async def delete(
        self,
        *,
        task_id: str,
    ) -> bool:
        """Delete a task."""
        values: dict[str, object] = {}
        values["task_id"] = task_id
        params = TasksDeleteParams.model_validate(values)
        return await self._core.request(
            TASKS_DELETE,
            params=params,
        )

    def updated(
        self,
        *,
        on_reopen: Callable[[], Awaitable[None] | None] | None = None,
    ) -> WebSocketStream[TaskUpdated]:
        """Stream task updates."""
        return self._core.open_message_stream(
            TASKS_UPDATED,
            on_reopen=on_reopen,
        )
