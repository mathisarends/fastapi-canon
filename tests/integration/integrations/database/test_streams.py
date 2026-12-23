from collections.abc import AsyncIterator

from dishka import Provider, Scope, provide
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_canon import (
    Composition,
    Feature,
    Inject,
    Scoped,
    WebSocket,
    WebSocketNamespace,
)
from fastapi_canon.integrations.database import Database


class Conversations:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def __call__(self, prompt: str) -> None:
        return None


class Tokens:
    pass


class ChatProvider(Provider):
    conversations = provide(Conversations, scope=Scope.REQUEST)
    tokens = provide(Tokens, scope=Scope.REQUEST)


def chat(namespace: WebSocketNamespace) -> Composition:
    feature = Feature(
        name="chat",
        providers=[ChatProvider],
        sockets=[WebSocket("/ws", namespaces=[namespace])],
    )
    return Composition(features=[feature], database=Database(url="sqlite://"))


def test_stream_holding_the_request_session_warns() -> None:
    session = WebSocketNamespace("session")

    @session.stream()
    async def run(
        prompt: str, conversations: Inject[Conversations]
    ) -> AsyncIterator[str]:
        yield prompt

    report = chat(session).check(FastAPI())

    [issue] = report.issues
    assert (issue.code, issue.severity) == ("canon.database.W001", "warning")
    assert issue.message == (
        "Message stream 'session.run' keeps a REQUEST-scoped database session "
        f"open for its lifetime through {__name__}.Conversations"
    )
    assert issue.hint == (
        "Inject Scoped[Conversations] and call it for each unit of work."
    )
    assert issue.feature_names == ("chat",)
    assert issue.locations[0] == "WEBSOCKET /ws (session.run)"


def test_stream_holding_a_plain_service_is_pointed_to_a_service_scope() -> None:
    session = WebSocketNamespace("session")

    @session.stream()
    async def run(prompt: str, database: Inject[AsyncSession]) -> AsyncIterator[str]:
        yield prompt

    [issue] = chat(session).check(FastAPI()).issues

    assert issue.hint == (
        "Inject a ServiceScope[AsyncSession] factory and open a short scope for "
        "each unit of work."
    )


def test_short_scopes_sessionless_services_and_methods_do_not_warn() -> None:
    session = WebSocketNamespace("session")

    @session.stream()
    async def run(
        prompt: str,
        conversations: Inject[Scoped[Conversations]],
        tokens: Inject[Tokens],
    ) -> AsyncIterator[str]:
        await conversations(prompt)
        yield prompt

    @session.method()
    async def save(prompt: str, conversations: Inject[Conversations]) -> None:
        await conversations(prompt)

    assert chat(session).check(FastAPI()).issues == ()
