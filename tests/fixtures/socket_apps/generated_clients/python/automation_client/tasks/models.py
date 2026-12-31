from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class _WireModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True)


class Task(_WireModel):
    done: bool = False
    id: str
    title: str


class TaskList(_WireModel):
    tasks: list[Task]


class TasksCreateParams(_WireModel):
    model_config = ConfigDict(extra="forbid")
    title: str


class TasksDeleteParams(_WireModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str


_WireModel.model_rebuild()
Task.model_rebuild()
TaskList.model_rebuild()
TasksCreateParams.model_rebuild()
TasksDeleteParams.model_rebuild()
