from fastapi_canon import Feature
from fastapi_canon.integrations import FeatureIntegrations
from fastapi_canon.integrations.opentelemetry import Instrumentation

from .application import TaskNotFound, TaskService
from .domain import TaskRepository
from .infrastructure.models import TaskModel
from .infrastructure.provider import TaskProvider
from .presentation.router import router

tasks = Feature(
    name="tasks",
    routers=(router,),
    providers=(TaskProvider,),
    integrations=FeatureIntegrations(
        tables=[TaskModel],
        instrumentation=[
            Instrumentation(port=TaskRepository),
            Instrumentation(port=TaskService, expected=[TaskNotFound]),
        ],
    ),
)
