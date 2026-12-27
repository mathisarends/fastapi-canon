from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .models import Task


class _WireModel(BaseModel):
    model_config = ConfigDict(validate_by_name=True)


class TaskUpdated(_WireModel):
    task: Task


_WireModel.model_rebuild()
TaskUpdated.model_rebuild()
