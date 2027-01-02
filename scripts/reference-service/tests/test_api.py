import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.features.tasks.application import TaskService
from app.main import composition, create_app
from app.platform.authentication.application import CurrentUser
from fastapi_canon.integrations.database import Database
from fastapi_canon.testing import Services, running


def test_composition_passes_preflight() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fastapi_canon",
            "check",
            "composition",
            "--app",
            "app.main:composition",
            "--require-complete",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_checked_in_migrations_match_the_task_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = tmp_path / "deployment.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{deployment}")
    command = [sys.executable, "-m", "alembic"]
    service = Path(__file__).resolve().parents[1]
    subprocess.run([*command, "upgrade", "head"], cwd=service, check=True, timeout=30)
    assert deployment.is_file()
    subprocess.run([*command, "check"], cwd=service, check=True, timeout=30)


@pytest.fixture
def application(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("AUTHENTICATION_LOCAL_USER_ID", str(UUID(int=1)))
    return create_app(
        composition.for_test(
            features=["health", "tasks"], integrations=[Database.for_test()]
        )
    )


@pytest.fixture
async def services(application: FastAPI) -> AsyncIterator[Services]:
    async with running(application) as started:
        yield started


@pytest.fixture
async def client(
    application: FastAPI, services: Services
) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=application),
        base_url="http://test",
        headers={"Authorization": "Bearer local-development-token"},
    ) as test_client:
        yield test_client


async def test_task_http_flow(client: AsyncClient) -> None:
    health = await client.get("/api/v1/health")
    assert health.json() == {"status": "ok"}

    created = await client.post("/api/v1/tasks", json={"title": "Ship the canon"})
    assert created.status_code == 201

    misspelled = await client.post("/api/v1/tasks", json={"title": "A", "titel": "B"})
    assert misspelled.status_code == 422

    task_id = created.json()["id"]
    completed = await client.post(f"/api/v1/tasks/{task_id}/completion")
    assert completed.status_code == 200
    assert completed.json()["completed"] is True

    listed = await client.get("/api/v1/tasks")
    assert listed.status_code == 200
    assert [task["id"] for task in listed.json()["items"]] == [task_id]

    openapi = (await client.get("/openapi.json")).json()
    operation_ids = {
        operation["operationId"]
        for path in openapi["paths"].values()
        for operation in path.values()
    }
    assert operation_ids == {
        "system.health",
        "tasks.complete",
        "tasks.create",
        "tasks.list_recent",
    }
    schemas = openapi["components"]["schemas"]
    assert schemas["CreateTaskRequest"]["additionalProperties"] is False
    assert "additionalProperties" not in schemas["TaskResponse"]


async def test_cannot_list_or_complete_another_users_task(
    client: AsyncClient, services: Services
) -> None:
    owner = CurrentUser(user_id=UUID(int=2))
    async with services.request(owner) as request:
        tasks = await request.get(TaskService)
        task = await tasks.create(title="Private task")
        assert task.user_id == owner.user_id

    listed = await client.get("/api/v1/tasks")
    assert listed.json() == {"items": []}
    response = await client.post(f"/api/v1/tasks/{task.id}/completion")
    assert response.status_code == 404
    assert response.json()["code"] == "task_not_found"


@pytest.mark.parametrize("authorization", ["", "Bearer invalid-token"])
async def test_tasks_require_authentication(
    client: AsyncClient, authorization: str
) -> None:
    response = await client.get(
        "/api/v1/tasks",
        headers={"Authorization": authorization},
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem["code"] == "authentication_required"
    assert (
        problem["type"] == "https://api.example.test/problems/authentication_required"
    )
    assert problem["detail"] == "Authentication required"
    assert "invalid-token" not in response.text


async def test_missing_task_has_the_documented_problem_contract(
    client: AsyncClient,
) -> None:
    response = await client.post(f"/api/v1/tasks/{UUID(int=1)}/completion")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem["code"] == "task_not_found"
    assert problem["detail"] == "The requested task does not exist."
    schema = (await client.get("/openapi.json")).json()
    completion = schema["paths"]["/api/v1/tasks/{task_id}/completion"]["post"]
    documented = completion["responses"]["404"]["content"]["application/problem+json"]
    assert documented["schema"]["$ref"] == "#/components/schemas/TaskNotFoundProblem"
    auth = completion["responses"]["401"]
    assert "WWW-Authenticate" in auth["headers"]
    assert auth["content"]["application/problem+json"]["schema"]["$ref"] == (
        "#/components/schemas/AuthenticationRequiredProblem"
    )


async def test_validation_uses_problem_details(client: AsyncClient) -> None:
    response = await client.post("/api/v1/tasks", json={"title": ""})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "validation_error"
