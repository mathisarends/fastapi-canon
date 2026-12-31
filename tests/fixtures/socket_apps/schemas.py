from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Application,
    Feature,
    Router,
    WebSocket,
)


class SearchResult(BaseModel):
    items: list[str]
    next_page_token: str | None = None


search = Router(namespace="search")


@search.ws.method()
async def run(
    project_id: str,
    query: str,
    max_results: int = 10,
) -> SearchResult:
    return SearchResult(items=[])


app = Application(
    features=[Feature(name="search", routers=[search])],
    websocket=WebSocket(version=3),
).build(FastAPI(title="Search API"))
