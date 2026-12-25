import pytest
from fastapi import APIRouter, Depends

from fastapi_canon import Error, Router, gate
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.routing import declares_mcp, mcp_groups


class Denied(Exception):
    pass


class Missing(Exception):
    pass


denied = Error(error=Denied, status=403, code="denied")
missing = Error(error=Missing, status=404, code="missing")


@gate(denied=denied)
def admit() -> bool:
    return True


@gate(denied=denied)
def owns() -> bool:
    return True


def jobs(**options: object) -> Router:
    router = Router(namespace="jobs", **options)  # type: ignore[arg-type]  # Router options under test.

    @router.mcp.tool(requires=[admit, owns])
    async def find() -> str:
        return "job"

    return router


def test_groups_inherit_gates_and_errors_from_including_routers() -> None:
    router = jobs(raises=[missing])
    parent = Router(requires=admit, raises=[denied], include=[router])

    [group] = mcp_groups([parent])

    [operation] = group.operations
    assert (group.namespace, group.ancestors) == ("jobs", (parent, router))
    assert group.raises == (denied, missing)
    assert [step.check.__name__ for step in group.steps(operation)] == ["admit", "owns"]
    assert len(group.dependencies(operation)) == 2


def test_routers_without_operations_form_no_group() -> None:
    plain = APIRouter()
    plain.include_router(Router(namespace="empty"))

    assert list(mcp_groups([plain])) == []
    assert not declares_mcp([plain])


def test_operations_below_a_plain_router_are_found() -> None:
    plain = APIRouter()
    plain.include_router(jobs())

    [group] = mcp_groups([plain])

    assert group.namespace == "jobs"
    assert declares_mcp([plain])


def allow() -> None:
    return None


@pytest.mark.parametrize(
    "parent",
    [
        lambda router: Router(dependencies=[Depends(allow)], include=[router]),
        lambda router: _including(APIRouter(dependencies=[Depends(allow)]), router),
    ],
    ids=["canon router", "plain router"],
)
def test_router_dependencies_above_operations_are_rejected(parent: object) -> None:
    root = parent(jobs())  # type: ignore[operator]  # Parametrized router factory.

    with pytest.raises(ConfigurationError, match=r"find\. Use requires= on the router"):
        list(mcp_groups([root]))


def _including(parent: APIRouter, router: Router) -> APIRouter:
    parent.include_router(router)
    return parent
