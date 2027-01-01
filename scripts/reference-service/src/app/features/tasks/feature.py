from fastapi_canon import Feature
from fastapi_canon.integrations.database import Tables
from fastapi_canon.integrations.opentelemetry import Instrumentation

from .application import TaskService
from .domain import TaskRepository
from .infrastructure.models import TaskModel
from .infrastructure.provider import TaskProvider
from .presentation.router import router

feature = Feature(
    name="tasks",
    routers=(router,),
    providers=(TaskProvider,),
    integrations=[
        Tables(TaskModel),
        Instrumentation(TaskRepository),
        Instrumentation(TaskService),
    ],
)
