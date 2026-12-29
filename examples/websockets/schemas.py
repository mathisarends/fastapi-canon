import json

from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    public,
)


class SearchResult(BaseModel):
    items: list[str]
    next_page_token: str | None = None


search = Router(requires=public, namespace="search")


@search.ws.method()
async def run(
    project_id: str,  # noqa: ARG001 -- the example shows the contract only
    query: str,  # noqa: ARG001 -- the example shows the contract only
    max_results: int = 10,  # noqa: ARG001 -- the example shows the contract only
) -> SearchResult:
    return SearchResult(items=[])


app = Composition(
    features=[Feature(name="search", routers=[search])],
    websocket=WebSocket(requires=public, version=3),
).build(FastAPI(title="Search API"))


def main() -> None:
    openrpc = export_contracts(
        app, kinds=("openrpc",), base_url="ws://localhost:8000"
    ).openrpc
    assert openrpc is not None
    print("OpenRPC method:")
    print(json.dumps(openrpc["methods"][0], indent=2))


if __name__ == "__main__":
    main()
