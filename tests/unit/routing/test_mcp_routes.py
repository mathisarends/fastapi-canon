import pytest

from fastapi_canon import Error, Router, gate
from fastapi_canon.errors import ConfigurationError


class Denied(Exception):
    pass


denied = Error(error=Denied, status=403, code="denied")


@gate(denied=denied)
def admit() -> bool:
    return True


def test_router_records_its_mcp_operations_in_declaration_order() -> None:
    mcp = Router(namespace="jobs").mcp

    @mcp.tool()
    async def find(job_id: str) -> str:
        return job_id

    @mcp.resource("jobs://{job_id}", requires=admit, mime_type="text/plain")
    async def read(job_id: str) -> str:
        return job_id

    @mcp.prompt(name="review", raises=[denied], title="Review")
    async def review_job() -> str:
        return "Review the job"

    tool, resource, prompt = mcp.operations
    assert (tool.kind, tool.name, tool.label) == ("tool", "find", "MCP tool 'find'")
    assert (resource.name, resource.options) == (
        "jobs://{job_id}",
        {"mime_type": "text/plain"},
    )
    assert [step.check.__name__ for step in resource.gates] == ["admit"]
    assert (prompt.name, prompt.raises, prompt.options) == (
        "review",
        (denied,),
        {"title": "Review"},
    )


def test_decorators_return_the_handler_unchanged() -> None:
    mcp = Router(namespace="jobs").mcp

    async def find(job_id: str) -> str:
        return job_id

    assert mcp.tool(name="lookup", requires=admit)(find) is find
    assert mcp.operations[0].function is find


@pytest.mark.parametrize("name", ["", 3])
def test_operation_names_must_be_non_empty_strings(name: object) -> None:
    mcp = Router(namespace="jobs").mcp

    with pytest.raises(ConfigurationError, match="non-empty string"):
        mcp.tool(name=name)  # type: ignore[arg-type]  # Invalid name under test.


@pytest.mark.parametrize("operation", ["tool", "resource", "prompt"])
def test_operations_reject_auth_before_registration(operation: str) -> None:
    mcp = Router(namespace="jobs").mcp
    args = ("jobs://all",) if operation == "resource" else ()

    with pytest.raises(ConfigurationError, match=r"auth=.*requires="):
        getattr(mcp, operation)(*args, auth=object())
    assert mcp.operations == ()


def test_annotations_reject_a_dict_before_registration() -> None:
    mcp = Router(namespace="jobs").mcp

    with pytest.raises(ConfigurationError, match=r"Use ToolAnnotations\(\.\.\.\)"):
        mcp.tool(annotations={"readOnlyHint": True})  # type: ignore[arg-type]  # Invalid annotations under test.
    with pytest.raises(ConfigurationError, match=r"Use Annotations\(\.\.\.\)"):
        mcp.resource("jobs://all", annotations={"priority": 1.0})  # type: ignore[arg-type]  # Invalid annotations under test.
    assert mcp.operations == ()


def test_resources_need_a_uri() -> None:
    mcp = Router(namespace="jobs").mcp

    with pytest.raises(ConfigurationError, match="An MCP resource needs a URI"):
        mcp.resource("")


def test_handlers_must_be_functions() -> None:
    mcp = Router(namespace="jobs").mcp

    with pytest.raises(ConfigurationError, match="An MCP prompt must be a function"):
        mcp.prompt()(len)


@pytest.mark.parametrize("operation", ["tool", "prompt"])
@pytest.mark.parametrize(
    ("options", "shown"),
    [
        ({"requires": admit}, "requires=..."),
        ({"requires": [admit], "raises": [denied]}, "requires=..., raises=..."),
        ({"title": "Find"}, "title=..."),
    ],
)
def test_options_beside_a_function_are_rejected(
    operation: str, options: dict[str, object], shown: str
) -> None:
    mcp = Router(namespace="jobs").mcp

    async def find() -> str:
        return "found"

    with pytest.raises(ConfigurationError) as raised:
        getattr(mcp, operation)(find, **options)

    assert f"router.mcp.{operation}({shown})(find)" in str(raised.value)
    assert mcp.operations == ()


def test_resources_reject_a_function_in_place_of_the_uri() -> None:
    mcp = Router(namespace="jobs").mcp

    async def read() -> str:
        return "text"

    with pytest.raises(ConfigurationError, match="An MCP resource needs a URI"):
        mcp.resource(read, requires=admit)  # type: ignore[arg-type]  # Invalid URI under test.
