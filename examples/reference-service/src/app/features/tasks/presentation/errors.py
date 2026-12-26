from app.features.tasks.application import TaskNotFound
from fastapi_canon import Error

task_not_found = Error(
    error=TaskNotFound,
    status=404,
    code="task_not_found",
    title="Task not found",
    detail="The requested task does not exist.",
)
