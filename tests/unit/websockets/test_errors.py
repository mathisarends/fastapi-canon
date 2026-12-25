import logging
from collections.abc import AsyncIterator
from typing import Annotated

import pytest
from pydantic import AfterValidator, BaseModel, ValidationError

from fastapi_canon import Error
from fastapi_canon.errors import ConfigurationError, ErrorConfigurationError
from fastapi_canon.websockets.definition import ServiceDefinition
from fastapi_canon.websockets.envelopes import CallFailure
from fastapi_canon.websockets.errors import (
    CallErrorCode,
    InternalError,
    InvalidParamsError,
    InvalidRequestError,
    MethodNotFoundError,
    ParseError,
    RequestCancelledError,
    RequestTimeoutError,
    ServerShuttingDownError,
)
from fastapi_canon.websockets.groups import OperationGroup, combine_snapshots
from tests.fixtures.contracts import contract_of
from tests.fixtures.websocket_calls import server_for


class TaskRef(BaseModel):
    task_id: int


class TaskNotFound(Exception):
    def __init__(self, task_id: int) -> None:
        super().__init__(f"task {task_id} is not in the database")
        self.task_id = task_id


class ArchivedTaskNotFound(TaskNotFound):
    pass


class TaskLocked(Exception):
    def __init__(self, owner: str) -> None:
        super().__init__(owner)
        self.owner = owner


def _task_ref(error: TaskNotFound) -> TaskRef:
    return TaskRef(task_id=error.task_id)


TASK_NOT_FOUND = Error(
    error=TaskNotFound,
    status=404,
    code="task_not_found",
    title="Task not found",
    extensions=_task_ref,
)
TASK_LOCKED = Error(
    error=TaskLocked,
    status=409,
    code="task_locked",
    title="Task locked",
    detail=lambda error: f"Locked by {error.owner}",
)


def _task_namespace() -> OperationGroup:
    tasks = OperationGroup("tasks", raises=[TASK_NOT_FOUND])

    @tasks.method(raises=[TASK_LOCKED])
    async def update(params: TaskRef) -> None:
        if params.task_id == 1:
            raise TaskLocked("ada")
        raise ArchivedTaskNotFound(params.task_id)

    @tasks.method()
    async def lock(params: TaskRef) -> None:
        raise TaskLocked("grace")

    return tasks


async def _call(
    namespace: OperationGroup, method: str, task_id: int | None = None
) -> CallFailure:
    response = await server_for(namespace).handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {} if task_id is None else {"task_id": task_id},
        }
    )
    assert isinstance(response, CallFailure)
    return response


@pytest.mark.parametrize(
    ("error", "numeric_code", "code", "message"),
    [
        (ParseError(), CallErrorCode.PARSE_ERROR, "parse_error", "Parse error"),
        (
            InvalidRequestError(),
            CallErrorCode.INVALID_REQUEST,
            "invalid_request",
            "Invalid request",
        ),
        (
            InternalError(),
            CallErrorCode.INTERNAL_ERROR,
            "internal_error",
            "Internal error",
        ),
        (
            RequestTimeoutError(),
            CallErrorCode.SERVER_ERROR,
            "request_timeout",
            "Request timeout",
        ),
        (
            RequestCancelledError(),
            CallErrorCode.REQUEST_CANCELLED,
            "request_cancelled",
            "Request cancelled",
        ),
        (
            ServerShuttingDownError(),
            CallErrorCode.SERVER_ERROR,
            "server_shutting_down",
            "Server shutting down",
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_builtin_errors_have_stable_wire_codes(
    error, numeric_code, code, message
) -> None:
    assert CallFailure.from_error(7, error).model_dump(mode="json") == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {
            "code": numeric_code,
            "message": message,
            "data": {"code": code, "details": None},
        },
    }


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        pytest.param(None, "Invalid request", id="default"),
        pytest.param("", "", id="empty"),
    ],
)
def test_only_none_selects_the_default_error_message(
    message: str | None, expected: str
) -> None:
    failure = CallFailure.from_error(1, InvalidRequestError(message=message))
    assert failure.error.message == expected


def test_method_not_found_names_the_method() -> None:
    failure = CallFailure.from_error(1, MethodNotFoundError("tasks.missing"))
    assert failure.error.code == CallErrorCode.METHOD_NOT_FOUND
    assert failure.model_dump(mode="json")["error"]["data"] == {
        "code": "method_not_found",
        "details": {"method": "tasks.missing"},
    }


def test_invalid_params_has_structured_issues() -> None:
    class Input(BaseModel):
        name: str

    with pytest.raises(ValidationError) as caught:
        Input.model_validate({})
    error = InvalidParamsError(caught.value)
    assert error.code == "validation_error"
    assert error.message == "Invalid params at params.name: Field required"
    assert error.details.issues[0].path == ["params", "name"]

    manual = InvalidParamsError(message="Invalid domain value")
    assert manual.details.issues == []
    assert manual.message == "Invalid domain value"


async def test_declared_errors_answer_with_a_problem() -> None:
    missing = await _call(_task_namespace(), "tasks.update", 7)
    locked = await _call(_task_namespace(), "tasks.update", 1)

    assert missing.model_dump(mode="json")["error"] == {
        "code": CallErrorCode.SERVER_ERROR,
        "message": "Task not found",
        "data": {
            "problem": {
                "type": "urn:fastapi-canon:problem/task_not_found",
                "title": "Task not found",
                "code": "task_not_found",
                "task_id": 7,
            }
        },
    }
    assert locked.error.code == CallErrorCode.SERVER_ERROR
    assert locked.error.message == "Task locked"
    assert locked.error.data.problem.code == "task_locked"
    assert locked.error.data.problem.detail == "Locked by ada"


async def test_errors_of_another_method_stay_internal(caplog) -> None:
    response = await _call(_task_namespace(), "tasks.lock", 2)

    assert response.error.code == CallErrorCode.INTERNAL_ERROR
    assert response.error.message == "Internal error"
    assert response.error.data.code == "internal_error"
    assert "tasks.lock raised undeclared error task_locked" in caplog.text


async def test_an_undeclared_notification_failure_is_only_logged(caplog) -> None:
    result = await server_for(_task_namespace()).handle(
        {"jsonrpc": "2.0", "method": "tasks.lock", "params": {"task_id": 1}}
    )
    assert result is None
    assert "tasks.lock raised undeclared error task_locked" in caplog.text


async def test_an_error_that_fails_to_render_becomes_an_internal_error(caplog) -> None:
    def broken_detail(error: TaskLocked) -> str:
        raise ValueError("bad detail")

    tasks = OperationGroup("tasks")
    broken = Error(
        error=TaskLocked, status=409, code="task_locked", detail=broken_detail
    )

    @tasks.method(raises=[broken])
    async def update() -> None:
        raise TaskLocked("ada")

    with caplog.at_level(logging.ERROR):
        failure = await _call(tasks, "tasks.update")

    assert failure.error.code == CallErrorCode.INTERNAL_ERROR
    assert "task_locked failed to render for operation tasks.update" in caplog.text


def test_contract_describes_inherited_and_local_errors() -> None:
    service = ServiceDefinition()
    service.socket("/tasks", groups=(_task_namespace(),))
    document = contract_of(service).to_openrpc()

    update = next(m for m in document["methods"] if m["name"] == "tasks.update")
    assert update["errors"] == [
        {
            "code": CallErrorCode.SERVER_ERROR,
            "message": error.title,
            "x-canon-code": error.code,
            "x-canon-problem-schema": {
                "$ref": f"#/components/schemas/{error.effective_schema_name}"
            },
            "x-canon-problem-type": f"urn:fastapi-canon:problem/{error.code}",
        }
        for error in (TASK_NOT_FOUND, TASK_LOCKED)
    ]


def _nested_namespaces() -> OperationGroup:
    root = OperationGroup("tasks", raises=[TASK_NOT_FOUND])
    child = root.namespace("admin", raises=[TASK_LOCKED])

    @root.method()
    async def read() -> None:
        raise TaskLocked("ada")

    @child.method()
    async def locked() -> None:
        raise TaskLocked("ada")

    @child.method()
    async def archived() -> None:
        raise ArchivedTaskNotFound(1)

    return root


@pytest.mark.parametrize(
    ("method", "code"),
    [
        pytest.param("tasks.admin.locked", "task_locked", id="own"),
        pytest.param("tasks.admin.archived", "task_not_found", id="inherited"),
    ],
)
async def test_child_namespaces_add_to_inherited_errors(method: str, code: str) -> None:
    response = await _call(_nested_namespaces(), method)
    assert response.error.data.problem.code == code


async def test_errors_of_a_child_namespace_do_not_reach_its_parent() -> None:
    root = _nested_namespaces()
    [child] = root.children

    assert root.raises == (TASK_NOT_FOUND,)
    assert child.raises == (TASK_NOT_FOUND, TASK_LOCKED)
    response = await _call(root, "tasks.read")
    assert response.error.data.code == "internal_error"


def test_combined_namespaces_inherit_the_errors_of_the_socket() -> None:
    source = _nested_namespaces()
    session = combine_snapshots(
        [source.snapshot(raises=[TASK_LOCKED])], raises=[TASK_LOCKED]
    )

    errors = {method.name: method.raises for method in session.freeze().methods}
    assert errors == {
        "tasks.read": (TASK_LOCKED, TASK_NOT_FOUND),
        "tasks.admin.locked": (TASK_LOCKED, TASK_NOT_FOUND),
        "tasks.admin.archived": (TASK_LOCKED, TASK_NOT_FOUND),
    }
    assert {method.raises for method in source.freeze().methods} == {
        (TASK_NOT_FOUND,),
        (TASK_NOT_FOUND, TASK_LOCKED),
    }


@pytest.mark.parametrize(
    ("task_id", "code"),
    [
        pytest.param(1, "task_archived", id="subclass"),
        pytest.param(2, "task_not_found", id="base"),
    ],
)
async def test_a_declared_subclass_wins_over_its_declared_base(
    task_id: int, code: str
) -> None:
    archived = Error(error=ArchivedTaskNotFound, status=410, code="task_archived")
    tasks = OperationGroup("tasks", raises=[TASK_NOT_FOUND, archived])

    @tasks.method()
    async def read(params: TaskRef) -> None:
        if params.task_id == 1:
            raise ArchivedTaskNotFound(1)
        raise TaskNotFound(params.task_id)

    response = await _call(tasks, "tasks.read", task_id)
    assert response.error.data.problem.code == code


@pytest.mark.parametrize("kind", ["method", "stream"])
def test_a_second_error_for_an_exception_is_rejected_at_registration(kind) -> None:
    channel = OperationGroup("tasks", raises=[TASK_NOT_FOUND])
    gone = Error(error=TaskNotFound, status=410, code="gone")

    async def read() -> None: ...

    async def events() -> AsyncIterator[TaskRef]:
        yield TaskRef(task_id=1)

    decorate, function = {
        "method": (channel.method, read),
        "stream": (channel.stream, events),
    }[kind]
    with pytest.raises(
        ErrorConfigurationError, match=r"TaskNotFound.*task_not_found.*gone"
    ):
        decorate(name="read", raises=[gone])(function)

    decorate(name="read")(function)
    protocol = channel.protocol
    [operation] = (*protocol.methods, *protocol.subscriptions)
    assert operation.raises == (TASK_NOT_FOUND,)


def test_conflicting_namespace_errors_are_rejected_at_creation() -> None:
    gone = Error(error=TaskNotFound, status=410, code="gone")
    with pytest.raises(ErrorConfigurationError, match="TaskNotFound"):
        OperationGroup("tasks", raises=[TASK_NOT_FOUND, gone])

    root = OperationGroup("tasks", raises=[TASK_NOT_FOUND])
    with pytest.raises(ErrorConfigurationError, match="TaskNotFound"):
        root.namespace("admin", raises=[gone])
    assert root.children == ()


@pytest.mark.parametrize(
    "raises",
    [
        pytest.param([TaskNotFound], id="exception-class"),
        pytest.param([InternalError], id="protocol-error"),
        pytest.param([InternalError()], id="protocol-error-instance"),
    ],
)
def test_raises_only_accepts_errors(raises) -> None:
    with pytest.raises(ErrorConfigurationError, match="Error instance"):
        OperationGroup("tasks", raises=raises)


@pytest.mark.parametrize("owner", [ServiceDefinition, OperationGroup])
@pytest.mark.parametrize("removed", ["errors", "rejects", "error_mapper"])
def test_error_mappings_beside_raises_are_removed(owner, removed) -> None:
    expected = TypeError if owner is OperationGroup else ConfigurationError
    with pytest.raises(expected, match=removed):
        owner(**{removed: ()})


def test_invalid_params_hide_union_validation_labels() -> None:
    def private_validator(value: str) -> str:
        raise ValueError(value)

    class Params(BaseModel):
        identifier: Annotated[str, AfterValidator(private_validator)] | int

    with pytest.raises(ValidationError) as invalid:
        Params.model_validate({"identifier": "private"})
    failure = InvalidParamsError(invalid.value)
    assert {tuple(i.path) for i in failure.details.issues} == {("params", "identifier")}
    assert "private" not in failure.message
