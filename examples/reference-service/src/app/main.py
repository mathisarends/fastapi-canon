from pathlib import Path

from fastapi import FastAPI
from starlette.types import Lifespan

from fastapi_canon import Composition, ErrorOptions
from fastapi_canon.integrations.database import AlembicMigrations, Database
from fastapi_canon.integrations.opentelemetry import Telemetry

from .authentication.feature import authentication
from .features.tasks.feature import tasks
from .presentation import health
from .settings import DatabaseSettings

composition = Composition(
    features=(authentication, tasks),
    prefix="/api/v1",
    errors=ErrorOptions(type_base="https://api.example.test/problems"),
    database=Database(
        url=DatabaseSettings().url,
        engine_options={"pool_pre_ping": True},
        migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
    ),
    telemetry=Telemetry.disabled(),
)


def create_app(
    plan: Composition = composition,
    *,
    title: str = "FastAPI Canon reference service",
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    app = FastAPI(title=title, lifespan=lifespan)
    app.include_router(health.router)
    return plan.build(app)


app = create_app()
