from dishka import DependencyKey
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon.diagnostics import CheckIssue, qualified_name
from fastapi_canon.integration import IntegrationContext
from fastapi_canon.traversal import iter_contract_routes
from fastapi_canon.websockets.routes import stream_dependencies


def check_stream_sessions(context: IntegrationContext) -> None:
    for router in (context.app.router, *context.routers):
        for path, route in iter_contract_routes(router.routes, include_mounts=False):
            streams = stream_dependencies(getattr(route, "endpoint", None))
            for stream, dependencies in streams:
                for dependency in dependencies:
                    if _holds_session(context, dependency):
                        context.report(_issue(path, stream, dependency))


def _holds_session(context: IntegrationContext, dependency: type) -> bool:
    return any(
        isinstance(key.type_hint, type) and issubclass(key.type_hint, AsyncSession)
        for key in context.request_dependencies(DependencyKey(dependency, ""))
    )


def _issue(path: str, stream: str, dependency: type) -> CheckIssue:
    qualified = qualified_name(dependency)
    return CheckIssue(
        "canon.database.W001",
        f"Message stream {stream!r} keeps a REQUEST-scoped database session open "
        f"for its lifetime through {qualified}",
        f"Inject Scoped[{dependency.__name__}] or a ServiceScope and open a short "
        "scope for each unit of work.",
        severity="warning",
        locations=(f"WEBSOCKET {path} ({stream})", qualified),
    )
