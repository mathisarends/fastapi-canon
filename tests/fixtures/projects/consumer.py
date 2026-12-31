from contextlib import aclosing

from httpx2 import AsyncClient

from .dist.python.projects_client import ProjectsClient


async def read_events(
    base_url: str,
    http_client: AsyncClient,
    project_id: int,
    *,
    limit: int | None = None,
) -> list[int]:
    values: list[int] = []
    async with (
        ProjectsClient(base_url, http_client=http_client) as client,
        aclosing(client.projects.events(project_id=project_id)) as events,
    ):
        async for event in events:
            values.append(event.sequence)
            if limit is not None and len(values) >= limit:
                break
    return values
