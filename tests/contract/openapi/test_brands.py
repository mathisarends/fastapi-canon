from dataclasses import dataclass
from typing import Annotated, ClassVar, NewType

import pytest
from fastapi import FastAPI, Query
from pydantic import BaseModel, Field, RootModel

from fastapi_canon import (
    Composition,
    Feature,
    Router,
    WebSocket,
    export_contracts,
    public,
)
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


def test_dataclass_and_model_fields_match_across_transports() -> None:
    contracts = export_contracts(app)
    assert contracts.openapi is not None
    assert contracts.openrpc is not None
    for document in (contracts.openapi, contracts.openrpc):
        schemas = document["components"]["schemas"]
        link = schemas["Link"]["properties"]
        assert schemas["Entry"]["properties"]["id"]["x-canon-brand"] == "TaskId"
        assert link["task_id"]["x-canon-brand"] == "TaskId"
        assert link["owners"]["items"]["anyOf"][0]["x-canon-brand"] == "UserId"
        assert schemas["User"]["properties"]["id"]["x-canon-brand"] == "UserId"


def test_generic_dataclass_keeps_its_type_arguments_per_use() -> None:
    @dataclass
    class Envelope[T]:
        value: T
        history: list[T | None]

    router = Router(requires=public, namespace="ids")

    @router.post("/ids")
    async def save(body: Envelope[TaskId]) -> Envelope[int]:
        return Envelope(body.value, list(body.history))

    @router.ws.method()
    async def latest() -> Envelope[TaskId]:
        return Envelope(TaskId(42), [None])

    api = Composition(
        websocket=WebSocket(requires=public),
        features=[Feature(name="ids", routers=[router])],
    ).build(FastAPI())
    documents = export_contracts(api).documents
    assert set(documents) == {"openapi", "openrpc"}
    operation = documents["openapi"]["paths"]["/ids"]["post"]
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    result = documents["openrpc"]["methods"][0]["result"]["schema"]
    for kind, schema in (("openapi", body), ("openrpc", result)):
        schemas = documents[kind]["components"]["schemas"]
        fields = schemas[schema["$ref"].rsplit("/", 1)[-1]]["properties"]
        assert fields["value"]["x-canon-brand"] == "TaskId"
        assert fields["history"]["items"]["anyOf"][0]["x-canon-brand"] == "TaskId"
    assert "x-canon-brand" not in str(
        documents["openapi"]["components"]["schemas"]["Envelope_int_"]
    )


def test_dataclass_export_only_resolves_instance_fields() -> None:
    class Cache:
        pass

    @dataclass(frozen=True, slots=True)
    class Record:
        id: "TaskId"
        cache: ClassVar["Cache"]

    api = FastAPI()

    @api.get(
        "/records", operation_id="records.get", status_code=200, response_model=Record
    )
    async def read() -> Record:
        return Record(TaskId(1))

    document = export_contracts(api).openapi
    assert document is not None
    properties = document["components"]["schemas"]["Record"]["properties"]
    assert set(properties) == {"id"}
    assert properties["id"]["x-canon-brand"] == "TaskId"


def test_recursive_dataclass_uses_directional_field_aliases() -> None:
    @dataclass(frozen=True, slots=True)
    class Node:
        key: Annotated[
            TaskId, Field(validation_alias="input_id", serialization_alias="output_id")
        ]
        child: "Node | None" = None

    router = Router(requires=public, namespace="tree")

    @router.post("/tree")
    async def save(node: Node) -> Node:
        return node

    @router.socket("/mirror")
    async def mirror(node: Node) -> Node:
        return node

    api = Composition(features=[Feature(name="tree", routers=[router])]).build(
        FastAPI()
    )
    documents = export_contracts(api).documents
    assert set(documents) == {"openapi", "openrpc"}
    for document in documents.values():
        schemas = document["components"]["schemas"]
        incoming = schemas["Node-Input"]["properties"]
        outgoing = schemas["Node-Output"]["properties"]
        assert incoming["input_id"]["x-canon-brand"] == "TaskId"
        assert outgoing["output_id"]["x-canon-brand"] == "TaskId"


def test_openrpc_brands_inline_results_inputs_and_socket_messages() -> None:
    document = export_contracts(app, kinds=("openrpc",)).openrpc
    assert document is not None
    schemas = document["components"]["schemas"]
    methods = {method["name"]: method for method in document["methods"]}
    select = methods["tasks.select"]
    task, team = select["params"]
    assert task["schema"]["x-canon-brand"] == "TaskId"
    assert team["schema"]["anyOf"][0]["x-canon-brand"] == "TeamKey"
    assert select["result"]["schema"]["x-canon-brand"] == "TaskId"
    owners = methods["tasks.owners"]["result"]["schema"]
    assert owners["items"]["anyOf"][0]["x-canon-brand"] == "UserId"
    assert document["x-canon-streams"][0]["payload"]["x-canon-brand"] == "TaskId"
    assert schemas["TasksEchoClientMessage"]["x-canon-brand"] == "TaskId"
    assert schemas["TasksEchoServerMessage"]["x-canon-brand"] == "TaskId"
    sockets = {item["name"]: item for item in document["x-canon-sockets"]}
    path = sockets["tasks.watch"]["variables"]["task_id"]
    assert path["schema"]["x-canon-brand"] == "TaskId"


def test_distinct_declarations_cannot_share_a_brand_across_transports() -> None:
    other = NewType("TaskId", int)
    router = Router(requires=public, namespace="tasks")

    @router.get("/task")
    async def read() -> TaskId:
        return TaskId(1)

    @router.ws.method()
    async def create() -> other:
        return other(2)

    api = Composition(
        websocket=WebSocket(requires=public),
        features=[Feature(name="tasks", routers=[router])],
    ).build(FastAPI())
    with pytest.raises(ConfigurationError, match="TaskId"):
        export_contracts(api)
    assert export_contracts(api, kinds=("openrpc",)).openrpc is not None
