from fastapi import FastAPI
from starlette.types import Lifespan

from fastapi_canon import Application, ErrorOptions
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.opentelemetry import Telemetry

from .authentication.feature import feature as authentication
from .features.tasks.feature import feature as tasks
from .presentation import health
from .settings import DatabaseSettings

database = Database(
    url=DatabaseSettings().url,
    engine_options={"pool_pre_ping": True},
)

composition = Application(
    features=(authentication, tasks),
    prefix="/api/v1",
    errors=ErrorOptions(type_base="https://api.example.test/problems"),
    integrations=[database, Telemetry.disabled()],
)


def create_app(
    plan: Application = composition,
    *,
    title: str = "FastAPI Canon reference service",
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    app = FastAPI(title=title, lifespan=lifespan)
    app.include_router(health.router)
    return plan.build(app)


app = create_app()
