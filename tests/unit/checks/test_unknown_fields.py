from pathlib import Path
from textwrap import dedent

from fastapi_canon.checks.policy import Policy
from fastapi_canon.checks.structure import Report, analyze_structure


def _scan(root: Path, files: dict[str, str]) -> Report:
    for name, body in files.items():
        (root / name).write_text(dedent(body), encoding="utf-8")
    policy = Policy((root,))
    return analyze_structure(
        policy, policy.enabled(["routing/undeclared-extra-fields"]), root
    )


def test_request_models_without_an_extra_policy_are_reported_once(
    tmp_path: Path,
) -> None:
    report = _scan(
        tmp_path,
        {
            "schemas.py": """\
            from pydantic import BaseModel, ConfigDict
            class Owner(BaseModel):
                name: str
            class CreateJob(BaseModel):
                model_config = ConfigDict(frozen=True)
                title: str
                owners: "list[Owner]"
            class Rename(BaseModel):
                title: str
            class Job(BaseModel):
                title: str
            """,
            "routes.py": """
            from typing import Annotated
            from fastapi import Body
            from fastapi_canon import Router
            from schemas import CreateJob, Job, Rename
            router = Router()
            @router.post("/")
            async def create(body: CreateJob) -> Job: ...
            @router.put("/")
            async def replace(body: list[CreateJob]) -> Job: ...
            @router.patch("/")
            async def rename(body: Annotated[Rename | None, Body()] = None) -> Job: ...
            """,
        },
    )
    assert [
        (item.path, item.line, item.severity, item.message.split()[0])
        for item in report.diagnostics
    ] == [
        ("schemas.py", 2, "warning", "Owner"),
        ("schemas.py", 4, "warning", "CreateJob"),
        ("schemas.py", 8, "warning", "Rename"),
    ]


def test_a_declared_policy_covers_subclasses_and_nested_models(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "schemas.py": """
            from typing import ClassVar, Literal
            from pydantic import BaseModel, ConfigDict
            CLOSED = ConfigDict(extra="forbid")
            class Request(BaseModel):
                model_config = CLOSED
            class Owner(Request):
                name: str
            type Tree = dict[str, Tree] | Owner
            class CreateJob(Request):
                model_config = ConfigDict(frozen=True)
                kind: Literal["job"]
                owners: dict[str, Owner]
                tree: Tree
                parent: "CreateJob | None" = None
            class Webhook(BaseModel):
                model_config: ClassVar[ConfigDict] = {"extra": "ignore"}
            class Keyword(BaseModel, extra="allow"): ...
            class Computed(BaseModel):
                model_config = ConfigDict(**options())
            """,
            "routes.py": """
            from fastapi_canon import Router
            from schemas import Computed, CreateJob, Keyword, Webhook
            router = Router()
            @router.post("/")
            async def create(body: CreateJob, hook: Webhook) -> None: ...
            @router.put("/")
            async def replace(body: Keyword, other: Computed) -> None: ...
            """,
        },
    )
    assert report.diagnostics == ()


def test_models_outside_the_request_body_stay(tmp_path: Path) -> None:
    report = _scan(
        tmp_path,
        {
            "routes.py": """
            from typing import Annotated
            from fastapi import Depends, Query
            from fastapi_canon import Inject, Router
            from pydantic import BaseModel
            from sqlmodel import SQLModel
            class Filters(BaseModel):
                status: str
            class Environment(BaseModel):
                region: str
            class Row(SQLModel):
                title: str
            class Job(BaseModel):
                title: str
            router = Router()
            @router.get("/")
            async def search(
                filters: Annotated[Filters, Query()],
                page: Filters = Depends(),
                *,
                environment: Inject[Environment],
            ) -> Job: ...
            @router.post("/")
            async def create(row: Row, limit: int) -> Job: ...
            @router.ws.method()
            async def rename(body: Job) -> None: ...
            """,
        },
    )
    assert report.diagnostics == ()
