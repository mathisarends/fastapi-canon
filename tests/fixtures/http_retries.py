from typing import Annotated

from fastapi import Body, FastAPI

from fastapi_canon import Composition, Feature, Router, public

tasks = Router(requires=public, prefix="/tasks", namespace="tasks")


@tasks.put("/{task_id}", idempotent=True)
async def rename(task_id: int, title: Annotated[str, Body()]) -> str:
    return title


@tasks.post("/")
async def create(title: Annotated[str, Body()]) -> str:
    return title


@tasks.get("/{task_id}", idempotent=True)
async def read(task_id: int) -> int:
    return task_id


@tasks.put("/{task_id}/file", idempotent=True)
async def upload(
    task_id: int, content: Annotated[bytes, Body(media_type="application/octet-stream")]
) -> int:
    return len(content)


app = Composition(features=[Feature(name="tasks", routers=[tasks])]).build(FastAPI())
