import json
from pathlib import Path

import pytest
from fastapi import FastAPI

from fastapi_canon import (
    Bundle,
    Composition,
    Feature,
    Router,
    WebSocket,
    public as public_access,
)
from fastapi_canon.codegen import GenerationError
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.errors import ConfigurationError


def create_app() -> FastAPI:
    public = Router(requires=public_access)
    internal = Router(requires=public_access)
    channel = Router(
        namespace="audit",
        websocket=WebSocket("/ws", requires=public_access, name="audit"),
    )

    @public.get("/orders", operation_id="orders.list")
    async def orders() -> list[str]:
        return []

    @internal.get("/reports", operation_id="reports.get")
    async def reports() -> str:
        return "report"

    @channel.ws.method(requires=public_access)
    async def ping() -> str:
        return "pong"

    sales = Bundle(name="sales", features=[Feature(name="orders", routers=[public])])
    admin = Bundle(
        name="admin",
        features=[Feature(name="reports", routers=[internal, channel])],
    )
    return Composition(bundles=[sales, admin]).build(FastAPI())


def test_each_sdk_uses_its_own_bundle_contract_online_and_offline(
    tmp_path: Path,
) -> None:
    path = _project(tmp_path)
    config = load_config(path)
    generate(config)
    web = json.loads((tmp_path / "web/.canon-app-sdk.json").read_bytes())
    admin = json.loads((tmp_path / "admin/api_client/.canon-app-sdk.json").read_bytes())
    assert web["operations"] == {
        "http:orders.list": {"client": "orders.list", "route": "GET /orders"}
    }
    assert set(admin["operations"]) == {"http:reports.get", "websocket:audit.ping"}
    full = json.loads((tmp_path / "contracts/openapi.json").read_bytes())
    assert set(full["paths"]) == {"/orders", "/reports"}
    assert all(
        step.status == "current" for step in generate(config, offline=True, check=True)
    )

    (tmp_path / "contracts/bundles/web.json").unlink()
    assert generate(config, check=True)[0].status == "drift"
    with pytest.raises(GenerationError, match="without --offline"):
        generate(config, offline=True)


def test_sdk_rejects_stale_or_unknown_bundle_selection(tmp_path: Path) -> None:
    path = _project(tmp_path)
    generate(load_config(path))
    path.write_text(
        path.read_text(encoding="utf-8").replace("sales", "unknown"), encoding="utf-8"
    )
    with pytest.raises(GenerationError, match="without --offline"):
        generate(load_config(path), offline=True)
    with pytest.raises(ValueError, match="Unknown bundle 'unknown'"):
        generate(load_config(path))


@pytest.mark.parametrize(
    "names", ['"sales"', "[]", '[" "]', '["sales", "sales"]', "[1]"]
)
def test_sdk_rejects_invalid_bundle_lists(tmp_path: Path, names: str) -> None:
    path = _project(tmp_path)
    path.write_text(
        path.read_text(encoding="utf-8").replace('["sales"]', names), encoding="utf-8"
    )
    with pytest.raises(ConfigurationError, match="include-bundles"):
        load_config(path)


def _project(root: Path) -> Path:
    path = root / "fastapi-canon.toml"
    path.write_text(
        f"""[codegen]
version = 2
app = "{__name__}:create_app"

[codegen.targets.web]
generator = "app-sdk"
language = "typescript"
output = "web"
include-bundles = ["sales"]

[codegen.targets.admin]
generator = "app-sdk"
language = "python"
output = "admin"
include-bundles = ["admin"]
""",
        encoding="utf-8",
    )
    return path
