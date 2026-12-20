from fastapi import FastAPI
from fastapi_canon import (
    Composition,
    Feature,
    WebSocket,
    export_contracts,
)
from pydantic import BaseModel


class StatusResult(BaseModel):
    status: str


class ProfileResult(BaseModel):
    name: str


session = WebSocket("/rpc", default_namespace="system", version=2)
account = session.namespace("account")


@session.method()
async def status() -> StatusResult:
    return StatusResult(status="ready")


@account.method(summary="Return the current profile.")
async def profile() -> ProfileResult:
    return ProfileResult(name="Mathis")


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
