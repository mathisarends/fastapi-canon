from uuid import UUID

from app.authentication.application import AuthenticatedPrincipal
from app.features.tasks.domain import Task, TaskRepository


class TaskNotFound(Exception):
    pass


class TaskService:
    def __init__(
        self, repository: TaskRepository, actor: AuthenticatedPrincipal
    ) -> None:
        self._repository = repository
        self._actor = actor

    async def create(self, *, title: str) -> Task:
        task = Task(user_id=self._actor.user_id, title=title)
        return await self._repository.save(task=task)

    async def list_recent(self, *, limit: int = 50) -> list[Task]:
        return await self._repository.list_recent(
            user_id=self._actor.user_id, limit=limit
        )

    async def complete(self, *, task_id: UUID) -> Task:
        task = await self._repository.get_by_id(
            task_id=task_id, user_id=self._actor.user_id
        )
        if task is None:
            raise TaskNotFound(task_id)
        return await self._repository.save(task=task.complete())
