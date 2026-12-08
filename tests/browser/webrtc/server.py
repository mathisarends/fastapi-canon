"""Serve the example sessions plus the compiled browser test page.

Run from the package directory: ``python -m tests.browser.webrtc.server``.
"""

import os
import subprocess
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from examples.webrtc.practice.app import practice_feature
from fastapi_canon import Composition
from fastapi_canon.codegen.config import load_config
from fastapi_canon.codegen.generate import generate

HERE = Path(__file__).parent

app = FastAPI()
app.mount("/static", StaticFiles(directory=HERE / "dist", check_dir=False))


@app.get(
    "/redirect",
    operation_id="navigation.redirect",
    status_code=307,
    response_class=RedirectResponse,
)
def redirect() -> RedirectResponse:
    return RedirectResponse("/health", status_code=307)


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(HERE / "index.html")


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    return {"status": "ok"}


app = Composition(features=[practice_feature]).build(app)


if __name__ == "__main__":
    generate(load_config(HERE / "sdk.toml"))
    tsc = HERE.parents[2] / "node_modules/typescript/bin/tsc"
    subprocess.run(
        ["node", str(tsc), "-p", str(HERE / "dist/sdk")], check=True, timeout=30
    )
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8765")))
