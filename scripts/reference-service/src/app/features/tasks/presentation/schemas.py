from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.platform.api.presentation import RequestSchema


class CreateTaskRequest(RequestSchema):
    title: str = Field(min_length=1, max_length=200)


class TaskResponse(BaseModel):
    id: UUID
    title: str
    completed: bool
    created_at: datetime


class TaskListResponse(BaseModel):
    items: list[TaskResponse]
