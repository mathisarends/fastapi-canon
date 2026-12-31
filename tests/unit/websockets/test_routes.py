from fastapi_canon.diagnostics import CheckResult
from fastapi_canon.integrations.base import CheckLog, RouteContext
from fastapi_canon.websockets.routes import DependencyRoots, RegisteredRoute


def test_dependencies_that_cannot_be_inspected_name_the_exception_type() -> None:
    def failing_roots() -> DependencyRoots:
        raise LookupError("secret")

    log = CheckLog([], [])
    route = RegisteredRoute(failing_roots, {}, operation_errors={}, streams=tuple)

    route.check(
        RouteContext(
            feature="tasks",
            path="/ws",
            container=None,
            external_container=False,
            available=lambda _key, _scope: True,
            log=log,
        )
    )

    [issue] = log.issues
    assert issue.code == "canon.providers.E002"
    assert issue.message == (
        "Dependencies at '/ws' could not be inspected (LookupError)"
    )
    assert log.results == [CheckResult("providers.websocket:tasks:/ws", "incomplete")]
