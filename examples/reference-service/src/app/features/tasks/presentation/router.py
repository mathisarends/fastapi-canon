from typing import Annotated
from uuid import UUID

from fastapi import Query, status
from fastapi_canon import APIRouter, Inject

from app.authentication.presentation import signed_in
from app.features.tasks.application import TaskService
from app.features.tasks.presentation.errors import task_not_found
from app.features.tasks.presentation.mapper import to_list_response, to_response
from app.features.tasks.presentation.schemas import (
    CreateTaskRequest,
    TaskListResponse,
    TaskResponse,
)

router = APIRouter(
    prefix="/tasks",
    namespace="tasks",
    tags=["tasks"],
    requires=signed_in,
)


@router.post(
    "",
    operation_id="tasks.create",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create(
    body: CreateTaskRequest,
    tasks: Inject[TaskService],
) -> TaskResponse:
    task = await tasks.create(title=body.title)
    return to_response(task)


@router.get(
    "",
    operation_id="tasks.list_recent",
    response_model=TaskListResponse,
    status_code=status.HTTP_200_OK,
)
async def list_recent(
    tasks: Inject[TaskService],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> TaskListResponse:
    recent = await tasks.list_recent(limit=limit)
    return to_list_response(recent)


@router.post(
    "/{task_id}/completion",
    operation_id="tasks.complete",
    response_model=TaskResponse,
    status_code=status.HTTP_200_OK,
    raises=[task_not_found],
)
async def complete(
    task_id: UUID,
    tasks: Inject[TaskService],
) -> TaskResponse:
    task = await tasks.complete(task_id=task_id)
    return to_response(task)
