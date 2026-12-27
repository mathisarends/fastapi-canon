import sys

import pytest
import uvicorn
from fastapi import FastAPI

from fastapi_canon.cli.serve import main, serve
from fastapi_canon.errors import ConfigurationError


def test_serve_names_the_extra_when_uvicorn_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(ConfigurationError, match=r"fastapi-canon\[server\]"):
        serve(FastAPI(), host="127.0.0.1", port=8000)


def test_timeouts_reach_uvicorn(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    configs = _served(monkeypatch, tmp_path_factory)
    code = main(
        [
            "--app=timed:app",
            "--port=0",
            "--ws-ping-interval=5",
            "--ws-ping-timeout=6",
            "--timeout-graceful-shutdown=35",
        ]
    )
    [config] = configs
    assert code == 0
    assert (config.ws_ping_interval, config.ws_ping_timeout) == (5, 6)
    assert config.timeout_graceful_shutdown == 35


def test_uvicorn_keeps_its_timeouts_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    configs = _served(monkeypatch, tmp_path_factory)
    code = main(["--app=timed:app", "--port=0"])
    [config] = configs
    default = uvicorn.Config(FastAPI())
    assert code == 0
    assert config.ws_ping_interval == default.ws_ping_interval
    assert config.ws_ping_timeout == default.ws_ping_timeout
    assert config.timeout_graceful_shutdown == default.timeout_graceful_shutdown


def _served(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> list[uvicorn.Config]:
    project = tmp_path_factory.mktemp("project")
    (project / "timed.py").write_text(
        "from fastapi import FastAPI\n"
        "from fastapi_canon import Composition\n"
        "app = Composition().build(FastAPI())\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(project)
    configs: list[uvicorn.Config] = []
    monkeypatch.setattr(
        uvicorn.Server, "run", lambda self, sockets: configs.append(self.config)
    )
    return configs
