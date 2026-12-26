from fastapi import FastAPI
from pydantic import BaseModel

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
)


class StatusResult(BaseModel):
    status: str


class ProfileResult(BaseModel):
    name: str


system = Router(namespace="system")
account = Router(namespace="account")


@system.ws.method()
async def status() -> StatusResult:
    return StatusResult(status="ready")


@account.ws.method(summary="Return the current profile.")
async def profile() -> ProfileResult:
    return ProfileResult(name="Mathis")


app = Composition(
    features=[Feature(name="service", routers=[system, account])],
    websocket=WebSocket(version=2),
).build(FastAPI(title="Service"))


def main() -> None:
    contract = export_contracts(app, kinds=("openrpc",)).openrpc
    assert contract is not None
    for method in contract["methods"]:
        print(method["name"])


if __name__ == "__main__":
    main()
