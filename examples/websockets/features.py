from fastapi import FastAPI
from fastapi_canon import (
    Composition,
    Feature,
    WebSocket,
    WebSocketNamespace,
    export_contracts,
)
from pydantic import BaseModel


class StatusResult(BaseModel):
    status: str


class ProfileResult(BaseModel):
    name: str


system = WebSocketNamespace("system")
account = WebSocketNamespace("account")


@system.method()
async def status() -> StatusResult:
    return StatusResult(status="ready")


@account.method(summary="Return the current profile.")
async def profile() -> ProfileResult:
    return ProfileResult(name="Mathis")


session = WebSocket("/rpc", namespaces=[system, account], version=2)
app = Composition(features=[Feature(name="service", sockets=[session])]).build(
    FastAPI(title="Service")
)


def main() -> None:
    contract = export_contracts(app, kinds=("openrpc",)).openrpc
    assert contract is not None
    for method in contract["methods"]:
        print(method["name"])


if __name__ == "__main__":
    main()
