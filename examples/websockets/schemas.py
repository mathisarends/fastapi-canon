import json

from fastapi import FastAPI
from fastapi_canon import (
    Composition,
    Feature,
    WebSocket,
    WebSocketNamespace,
    export_contracts,
)
from pydantic import BaseModel


class SearchResult(BaseModel):
    items: list[str]
    next_page_token: str | None = None


search = WebSocketNamespace("search")


@search.method()
async def run(project_id: str, query: str, max_results: int = 10) -> SearchResult:
    return SearchResult(items=[])


socket = WebSocket("/rpc", namespaces=[search], version=3)
app = Composition(features=[Feature(name="search", sockets=[socket])]).build(
    FastAPI(title="Search API")
)


def main() -> None:
    openrpc = export_contracts(
        app, kinds=("openrpc",), base_url="ws://localhost:8000"
    ).openrpc
    assert openrpc is not None
    print("OpenRPC method:")
    print(json.dumps(openrpc["methods"][0], indent=2))


if __name__ == "__main__":
    main()
