import sys

import pytest
from fastapi import FastAPI

from fastapi_canon.cli.serve import serve
from fastapi_canon.errors import ConfigurationError


def test_serve_names_the_extra_when_uvicorn_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(ConfigurationError, match=r"fastapi-canon\[server\]"):
        serve(FastAPI(), host="127.0.0.1", port=8000)
