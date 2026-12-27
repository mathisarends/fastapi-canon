from pydantic import TypeAdapter

from automation_client.transport.contracts import (
    BrowserScreencastStartParams,
    BrowserTabsOpenParams,
    Tab,
    Task,
    TaskList,
    TasksCreateParams,
    TasksDeleteParams,
    TaskUpdated,
)

from .internal import WebSocketRouteInfo, WebSocketStreamInfo

BROWSER_TABS_OPEN: WebSocketRouteInfo[BrowserTabsOpenParams, Tab] = WebSocketRouteInfo(
    method="browser.tabs.open",
    result_adapter=TypeAdapter(Tab),
    params_adapter=TypeAdapter(BrowserTabsOpenParams),
    connection="browser",
)

BROWSER_SCREENCAST_START: WebSocketRouteInfo[BrowserScreencastStartParams, None] = (
    WebSocketRouteInfo(
        method="browser.screencast.start",
        result_adapter=TypeAdapter(None),
        params_adapter=TypeAdapter(BrowserScreencastStartParams),
        connection="streaming",
    )
)

TASKS_LIST: WebSocketRouteInfo[None, TaskList] = WebSocketRouteInfo(
    method="tasks.list",
    result_adapter=TypeAdapter(TaskList),
    params_adapter=TypeAdapter(None),
    connection="production",
)

TASKS_CREATE: WebSocketRouteInfo[TasksCreateParams, Task] = WebSocketRouteInfo(
    method="tasks.create",
    result_adapter=TypeAdapter(Task),
    params_adapter=TypeAdapter(TasksCreateParams),
    connection="production",
)

TASKS_DELETE: WebSocketRouteInfo[TasksDeleteParams, bool] = WebSocketRouteInfo(
    method="tasks.delete",
    result_adapter=TypeAdapter(bool),
    params_adapter=TypeAdapter(TasksDeleteParams),
    connection="production",
)

TASKS_UPDATED: WebSocketStreamInfo[TaskUpdated] = WebSocketStreamInfo(
    method="tasks.updated",
    payload_adapter=TypeAdapter(TaskUpdated),
    connection="production",
)
