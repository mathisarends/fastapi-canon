from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from dishka import Provider
from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Inject, Router, WebSocket, public


@dataclass(frozen=True, slots=True)
class ProjectDeleted:
    storage_id: UUID


class Projects(Protocol):
    async def delete(self, project_id: int) -> UUID | None:
        """Remove the project and return its permanent storage key if it existed."""


class ProjectEvents(Protocol):
    async def enqueue(self, event: ProjectDeleted) -> None:
        """Record a cleanup request in the project's transaction."""


@dataclass(frozen=True, slots=True)
class DeleteProject:
    projects: Projects
    events: ProjectEvents

    async def __call__(self, project_id: int) -> bool:
        storage_id = await self.projects.delete(project_id)
        if storage_id is None:
            return False
        await self.events.enqueue(ProjectDeleted(storage_id))
        return True


def create_app(services: Provider) -> FastAPI:
    router = Router(requires=public)
    projects = Router(requires=public, namespace="projects")

    @router.delete("/projects/{project_id}")
    @projects.ws.method()
    async def remove(project_id: int, delete_project: Inject[DeleteProject]) -> bool:
        return await delete_project(project_id)

    feature = Feature(name="projects", routers=[router, projects], providers=[services])
    composition = Composition(websocket=WebSocket(requires=public), features=[feature])
    return composition.build(FastAPI())
