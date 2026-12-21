from pathlib import Path

from fastapi import FastAPI
from fastapi_canon import Composition, ErrorOptions
from fastapi_canon.integrations import AppIntegrations
from fastapi_canon.integrations.database import AlembicMigrations, Database
from fastapi_canon.integrations.opentelemetry import Telemetry

from app.authentication.feature import authentication
from app.features.tasks.feature import tasks
from app.presentation import health
from app.settings import DatabaseSettings

FEATURES = (authentication, tasks)


def create_app(  # smelt: ignore[visibility/prefer-private-symbol] -- external API
    *, database: Database | None = None, telemetry: Telemetry | None = None
) -> FastAPI:
    app = FastAPI(title="FastAPI Canon reference service")
    app.include_router(health.router)
    composition = Composition(
        features=FEATURES,
        prefix="/api/v1",
        errors=ErrorOptions(type_base="https://api.example.test/problems"),
        integrations=AppIntegrations(
            database=database if database is not None else configured_database(),
            telemetry=telemetry if telemetry is not None else Telemetry.disabled(),
        ),
    )
    return composition.build(app)


def configured_database() -> Database:
    return Database(
        url=DatabaseSettings().url,
        engine_options={"pool_pre_ping": True},
        migrations=AlembicMigrations(directory=Path(__file__).parent / "migrations"),
    )


app = create_app()
