from typing import Annotated, NewType

import pytest
from fastapi import FastAPI, Query
from pydantic import BaseModel, RootModel

from fastapi_canon import export_contracts
from fastapi_canon.codegen.openapi import validate_contract
from fastapi_canon.errors import ConfigurationError
from tests.fixtures.app_sdk_ids import TaskId, app


def test_newtypes_follow_http_parameters_and_model_references() -> None:
    document = export_contracts(app).openapi
    assert document is not None
    validate_contract(document)
    operation = document["paths"]["/tasks/{task_id}"]["get"]
    params = {p["name"]: p["schema"] for p in operation["parameters"]}
    assert params["task_id"]["x-canon-brand"] == "TaskId"
    assert params["owner_id"]["anyOf"][0]["x-canon-brand"] == "UserId"
    assert params["group"]["anyOf"][0]["x-canon-brand"] == "TeamKey"
    trace = params["trace-id"]["anyOf"][0]
    assert trace["x-canon-brand"] == "TraceId"
    assert trace["format"] == "uuid"
    models = document["components"]["schemas"]
    assert models["TaskIds"]["items"]["x-canon-brand"] == "TaskId"
    fields = models["Task-Output"]["properties"]
    assert fields["id"] == models["Task-Input"]["properties"]["id"]
    assert fields["id"]["x-canon-brand"] == "TaskId"
    assert fields["owner_id"]["x-canon-brand"] == "UserId"
    assert fields["related"]["items"]["anyOf"][0]["x-canon-brand"] == "TaskId"
    assert fields["teams"]["additionalProperties"]["x-canon-brand"] == "TeamKey"
    assert models["User"]["properties"]["id"]["x-canon-brand"] == "UserId"
    assert "x-canon-brand" not in fields["priority_id"]
    for model, alias in [
        ("Assignment-Input", "assign_to"),
        ("Assignment-Output", "assigned_to"),
    ]:
        assert models[model]["properties"][alias]["x-canon-brand"] == "UserId"
    assert "x-canon-brand" not in str(app.openapi())


def test_query_model_and_root_response_keep_only_supported_brands() -> None:
    Weight = NewType("Weight", float)

    class Filters(BaseModel):
        task: TaskId
        weight: Weight

    class Result(RootModel[tuple[TaskId, int]]):
        pass

    api = FastAPI()

    @api.get("/ids", operation_id="ids.get", status_code=200, response_model=Result)
    async def read(filters: Annotated[Filters, Query()]) -> Result:
        return Result((filters.task, 1))

    document = export_contracts(api).openapi
    assert document is not None
    task, weight = document["paths"]["/ids"]["get"]["parameters"]
    assert task["schema"]["x-canon-brand"] == "TaskId"
    assert "x-canon-brand" not in weight["schema"]
    items = document["components"]["schemas"]["Result"]["prefixItems"]
    assert items == [
        {"type": "integer", "x-canon-brand": "TaskId"},
        {"type": "integer"},
    ]


def test_distinct_declarations_cannot_share_a_brand() -> None:
    first = NewType("Duplicate", int)
    second = NewType("Duplicate", int)
    api = FastAPI()

    @api.get("/ids", operation_id="ids.get", status_code=200, response_model=second)
    async def read(value: first) -> int:
        return value

    with pytest.raises(ConfigurationError, match="Duplicate"):
        export_contracts(api)
