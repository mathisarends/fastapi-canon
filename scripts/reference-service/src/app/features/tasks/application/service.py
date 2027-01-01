from uuid import UUID

from app.features.tasks.domain import Task, TaskRepository
from app.platform.authentication.application import CurrentUser

from .errors import TaskNotFound


class TaskService:
    def __init__(self, repository: TaskRepository, current_user: CurrentUser) -> None:
        self._repository = repository
        self._current_user = current_user

    async def create(self, *, title: str) -> Task:
        task = Task(user_id=self._current_user.user_id, title=title)
        return await self._repository.save(task=task)

    async def list_recent(self, *, limit: int = 50) -> list[Task]:
        return await self._repository.list_recent(
            user_id=self._current_user.user_id, limit=limit
        )

    async def complete(self, *, task_id: UUID) -> Task:
        task = await self._repository.get_by_id(
            task_id=task_id, user_id=self._current_user.user_id
        )
        if task is None:
            raise TaskNotFound(task_id)
        return await self._repository.save(task=task.complete())
