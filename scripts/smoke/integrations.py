import asyncio
import sys
from collections.abc import AsyncIterator
from importlib.util import find_spec
from typing import Annotated

from fastapi import FastAPI, Form, Response, UploadFile
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr

_MCP_SMOKE_TIMEOUT_SECONDS = 10


class UploadSummary(BaseModel):
    names: list[str | None]
    hex: str
    title: str
    note: str | None


def _main() -> None:
    selected = set(sys.argv[1:])
    _logging_check(selected)
    _settings_check(selected)
    if selected == {"fastapi-canon"}:
        _missing_extras_check()
    _database_check(selected)
    _mcp_check(selected)
    if "--uploads" in selected:
        _uploads_check()


def _logging_check(selected: set[str]) -> None:
    from fastapi_canon import Application
    from fastapi_canon.errors import MissingDependencyError
    from fastapi_canon.integrations import logging

    if "--logging" in selected:
        app = Application(name="smoke", integrations=[logging.Logging()]).build()
        with TestClient(app) as client:
            assert client.get("/absent").headers["X-Request-ID"]
    elif selected == {"fastapi-canon"}:
        assert find_spec("structlog") is None
        for name in ("Logging", "log_context", "uvicorn_config", "UvicornConfig"):
            try:
                value = getattr(logging, name)
                if name == "Logging":
                    value()
            except MissingDependencyError as error:
                assert "fastapi-canon[logging]" in str(error)
            else:
                raise SystemExit(f"Enabled {name} without the logging extra")


def _settings_check(selected: set[str]) -> None:
    from fastapi_canon.integrations.logging import Redaction

    if "pydantic_settings" in sys.modules:
        raise SystemExit("Core imports loaded pydantic-settings")
    if "--settings" not in selected and selected != {"fastapi-canon"}:
        return
    try:
        from fastapi_canon.integrations.settings import Settings
    except ModuleNotFoundError as error:
        assert "--settings" not in selected
        assert "fastapi-canon[settings]" in str(error)
        return
    assert "--settings" in selected

    class ServiceSettings(Settings):
        credential: SecretStr

    redact = Redaction().processor()
    settings = ServiceSettings(credential=SecretStr("installed-secret"))
    event = {"event": settings.credential.get_secret_value()}
    assert redact(None, "info", event) == {"event": "[REDACTED]"}


def _missing_extras_check() -> None:
    from fastapi_canon import Application
    from fastapi_canon.errors import MissingDependencyError
    from fastapi_canon.integrations.mcp import Mcp
    from fastapi_canon.integrations.opentelemetry import Telemetry

    Application().build()
    try:
        from fastapi_canon.integrations.database import Database
    except MissingDependencyError as error:
        assert "fastapi-canon[database]" in str(error)
    else:
        raise SystemExit(f"Imported {Database} without the database extra")
    for integration, extra in ((Mcp(), "mcp"), (Telemetry(), "otel")):
        try:
            Application(integrations=[integration]).build()
        except MissingDependencyError as error:
            assert f"fastapi-canon[{extra}]" in str(error)
        else:
            raise SystemExit(f"Enabled {integration} without the {extra} extra")


def _uploads_check() -> None:
    from fastapi_canon import Application, CanonResponse, Feature, Router

    router = Router(namespace="files")

    @router.post("/upload")
    async def upload(
        document: UploadFile,
        attachments: list[UploadFile],
        *,
        title: Annotated[str, Form()],
        note: Annotated[str | None, Form()] = None,
    ) -> UploadSummary:
        names = [item.filename for item in [document, *attachments]]
        return UploadSummary(
            names=names,
            hex=(await document.read()).hex(),
            title=title,
            note=note,
        )

    @router.get("/download", response=CanonResponse.binary("application/octet-stream"))
    async def download() -> Response:
        return Response(b"\x00\xffCanon", media_type="application/octet-stream")

    app = Application(features=(Feature(name="files", routers=[router]),)).build(
        FastAPI()
    )
    with TestClient(app) as client:
        uploaded = client.post(
            "/upload",
            files=[
                ("document", ("report.bin", b"\x00\xffCanon")),
                ("attachments", ("first.txt", b"first")),
                ("attachments", ("empty.txt", b"")),
            ],
            data={"title": "Report"},
        )
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json() == {
            "names": ["report.bin", "first.txt", "empty.txt"],
            "hex": b"\x00\xffCanon".hex(),
            "title": "Report",
            "note": None,
        }
        downloaded = client.get("/download")
        assert downloaded.status_code == 200
        assert downloaded.content == b"\x00\xffCanon"
    assert (
        "multipart/form-data"
        in app.openapi()["paths"]["/upload"]["post"]["requestBody"]["content"]
    )


def _mcp_check(selected: set[str]) -> None:
    from fastapi_canon.integrations.mcp import Mcp

    assert Mcp().path == "/mcp"
    if "--mcp" not in selected:
        assert "fastmcp" not in sys.modules
        return

    import httpx2
    from dishka import Provider, Scope, provide
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport
    from fastmcp.utilities.asgi_transport import StreamingASGITransport

    from fastapi_canon import Application, Feature, Inject, Router

    events: list[str] = []

    class Services(Provider):
        @provide(scope=Scope.REQUEST)
        async def label(self) -> AsyncIterator[str]:
            events.append("open")
            try:
                yield "installed"
            finally:
                events.append("close")

    router = Router(namespace="smoke")

    @router.mcp.tool(task="--mcp-tasks" in selected)
    async def echo(value: str, label: Inject[str]) -> str:
        return f"{label}:{value}"

    options = Mcp()
    if "--mcp-tasks" in selected:
        from fastmcp_tasks import TasksExtension

        options = Mcp(extensions=(TasksExtension(),))
    feature = Feature(name="installed-mcp", routers=[router], providers=[Services])
    app = Application(features=[feature], integrations=[options]).build(FastAPI())

    def factory(**kwargs: object) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=StreamingASGITransport(app), **kwargs)

    async def exercise() -> None:
        transport = StreamableHttpTransport(
            "http://testserver/mcp", httpx_client_factory=factory
        )
        async with (
            asyncio.timeout(_MCP_SMOKE_TIMEOUT_SECONDS),
            app.router.lifespan_context(app),
            Client(transport, timeout=5) as client,
        ):
            tools = await client.list_tools()
            assert [tool.name for tool in tools] == ["smoke_echo"]
            assert set(tools[0].input_schema["properties"]) == {"value"}
            result = await client.call_tool("smoke_echo", {"value": "ok"})
            assert result.data == "installed:ok"
        assert events == ["open", "close"]

    asyncio.run(exercise())


def _database_check(selected: set[str]) -> None:
    if "--database" not in selected:
        return
    from sqlalchemy.ext.asyncio import AsyncSession

    from fastapi_canon.integrations.database import Database, Tables

    session_class: type[AsyncSession] = AsyncSession
    if "--sqlmodel" in selected:
        from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelSession

        session_class = SQLModelSession
    Database(url="sqlite://", session_class=session_class)
    assert "alembic" not in sys.modules
    if "--sqlite" not in selected:
        return

    async def exercise() -> None:
        from dishka import Scope
        from sqlalchemy import Column, MetaData, String, Table, insert, select

        from fastapi_canon import Application, Feature

        table = Table("items", MetaData(), Column("name", String(80), primary_key=True))
        app = Application(
            features=[Feature(name="items", integrations=[Tables(table)])],
            integrations=[Database.for_test(session_class=session_class)],
        ).build(FastAPI())
        async with app.router.lifespan_context(app):
            async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
                session = await scope.get(AsyncSession)
                await session.execute(insert(table).values(name="persisted"))
            async with app.state.dishka_container(scope=Scope.REQUEST) as scope:
                session = await scope.get(AsyncSession)
                assert (await session.scalars(select(table.c.name))).all() == [
                    "persisted"
                ]

    asyncio.run(exercise())
    assert "alembic" not in sys.modules


if __name__ == "__main__":
    _main()
