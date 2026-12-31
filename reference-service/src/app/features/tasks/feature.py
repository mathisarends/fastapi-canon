from fastapi_canon import Feature

from .application import TaskService
from .domain import TaskRepository
from .infrastructure.models import TaskModel
from .infrastructure.provider import TaskProvider
from .presentation.router import router

feature = Feature(
    name="tasks",
    routers=(router,),
    providers=(TaskProvider,),
    tables=[TaskModel],
    instrumentation=[TaskRepository, TaskService],
)
