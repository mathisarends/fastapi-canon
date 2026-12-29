import json
from pathlib import Path

from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Router, public
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate
from fastapi_canon.codegen.openapi import validate_contract


def create_app() -> FastAPI:
    router = Router(requires=public, tags=["items"])

    @router.get("/items", operation_id="items.list")
    async def items() -> list[str]:
        return []

    app = FastAPI(openapi_tags=[{"name": "items", "summary": "Items"}])
    return Composition(features=[Feature(name="items", routers=[router])]).build(app)


def test_generate_writes_the_version_its_document_needs(tmp_path: Path) -> None:
    path = tmp_path / "fastapi-canon.toml"
    path.write_text(
        f"""[codegen]
version = 2
app = "{__name__}:create_app"

[codegen.targets.python]
generator = "app-sdk"
language = "python"
output = "clients"
""",
        encoding="utf-8",
    )
    config = load_config(path)

    generate(config)

    document = json.loads((tmp_path / "contracts/openapi.json").read_bytes())
    assert document["openapi"] == "3.2.0"
    validate_contract(document)
    assert all(step.status == "current" for step in generate(config, check=True))
