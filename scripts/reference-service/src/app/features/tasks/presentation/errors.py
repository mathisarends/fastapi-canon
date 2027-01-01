from app.features.tasks.application import TaskNotFound
from fastapi_canon.error import NotFound

NOT_FOUND = NotFound(
    TaskNotFound,
    code="task_not_found",
    detail="The requested task does not exist.",
)
