from dataclasses import replace

from fastapi import FastAPI

from fastapi_canon.integrations.opentelemetry import Telemetry
from tests.fixtures import settings_processes, settings_references_app

shutdowns: list[str] = []

app = settings_processes.application.build(FastAPI(docs_url=None))
worker_app = settings_processes.create_worker().build()
referenced = settings_references_app.application.build()
plain = FastAPI()


def create_app() -> FastAPI:
    application = replace(
        settings_processes.application,
        integrations=[
            replace(Telemetry.disabled(), shutdown=lambda: shutdowns.append("sdk"))
        ],
    )
    return application.build()
