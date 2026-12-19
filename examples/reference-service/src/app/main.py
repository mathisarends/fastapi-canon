from __future__ import annotations

from fastapi import FastAPI
from fastapi_canon import Composition, ErrorOptions, Feature
from fastapi_canon.integrations.opentelemetry import Telemetry

from app.authentication.feature import authentication
from app.features.tasks.feature import tasks
from app.infrastructure.database.provider import DatabaseProvider
from app.presentation import health

FEATURES: tuple[Feature, ...] = (
    Feature(name="database", providers=[DatabaseProvider]),
    authentication,
    tasks,
)


def create_app(  # smelt: ignore[visibility/prefer-private-symbol] -- external API
    *, telemetry: Telemetry | None = None
) -> FastAPI:
    app = FastAPI(title="FastAPI Canon reference service")
    app.include_router(health.router)
    composition = Composition(
        features=FEATURES,
        prefix="/api/v1",
        errors=ErrorOptions(type_base="https://api.example.test/problems"),
        integrations=[telemetry if telemetry is not None else Telemetry.disabled()],
    )
    return composition.build(app)


app = create_app()
