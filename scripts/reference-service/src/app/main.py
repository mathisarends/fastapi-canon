from fastapi import FastAPI

from fastapi_canon import Application, ErrorOptions
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.opentelemetry import Telemetry

from .features.tasks.feature import feature as tasks
from .platform.authentication.feature import feature as authentication
from .platform.health.feature import feature as health
from .settings import DatabaseSettings

database = Database(
    url=DatabaseSettings().url,
    engine_options={"pool_pre_ping": True},
)

composition = Application(
    features=(authentication, health, tasks),
    prefix="/api/v1",
    errors=ErrorOptions(type_base="https://api.example.test/problems"),
    integrations=[database, Telemetry.disabled()],
)


def create_app(
    plan: Application = composition,
    *,
    title: str = "FastAPI Canon reference service",
) -> FastAPI:
    return plan.build(FastAPI(title=title))


app = create_app()
