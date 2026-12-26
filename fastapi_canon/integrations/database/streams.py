from inspect import getattr_static, iscoroutinefunction

from dishka import DependencyKey
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon.diagnostics import CheckIssue, qualified_name
from fastapi_canon.integration import IntegrationRoute, RouteContext
from fastapi_canon.websockets.routes import RegisteredRoute


def check_stream_sessions(route: IntegrationRoute, context: RouteContext) -> None:
    if not isinstance(route, RegisteredRoute):
        return
    for stream, dependencies in route.streams():
        for dependency in dependencies:
            if _holds_session(context, dependency):
                context.report(_issue(context, stream, dependency))


def _holds_session(context: RouteContext, dependency: type) -> bool:
    return any(
        isinstance(key.type_hint, type) and issubclass(key.type_hint, AsyncSession)
        for key in context.request_dependencies(DependencyKey(dependency, ""))
    )


def _issue(context: RouteContext, stream: str, dependency: type) -> CheckIssue:
    qualified = qualified_name(dependency)
    name = dependency.__name__
    use_case = iscoroutinefunction(getattr_static(dependency, "__call__", None))
    repair = (
        f"Inject Scoped[{name}] and call it for each unit of work."
        if use_case
        else f"Inject a ServiceScope[{name}] factory and open a short scope for "
        "each unit of work."
    )
    return CheckIssue(
        "canon.database.W001",
        f"Message stream {stream!r} keeps a REQUEST-scoped database session open "
        f"for its lifetime through {qualified}",
        repair,
        severity="warning",
        feature_names=(context.feature,),
        locations=(f"WEBSOCKET {context.path} ({stream})", qualified),
    )
