import asyncio
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from starlette.types import ASGIApp, Receive, Scope, Send

from tests.fixtures.projects.app import create_app
from tests.fixtures.server import serve


@dataclass
class Session:
    refreshed: bool = False
    refreshes: int = 0


class Admission:
    def __init__(self, app: ASGIApp, session: Session) -> None:
        self.app = app
        self.session = session

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket" and not self.session.refreshed:
            await receive()
            await send(
                {
                    "type": "websocket.close",
                    "code": 1008,
                    "reason": "credentials_expired",
                }
            )
            return
        await self.app(scope, receive, send)


async def test_migration_consumers_run_against_real_http_sse_and_websocket(
    tmp_path: Path,
) -> None:
    root = Path(__file__).parents[3]
    node = shutil.which("node")
    compiler = root / "node_modules/typescript/bin/tsc"
    if node is None or not compiler.is_file():
        pytest.skip("Install Node and the root pnpm dependencies")
    project = tmp_path / "tests/fixtures/projects"
    project.mkdir(parents=True)
    (tmp_path / "tests/__init__.py").touch()
    (tmp_path / "tests/fixtures/__init__.py").touch()
    for name in (
        "__init__.py",
        "app.py",
        "consumer.py",
        "consumer.ts",
        "tsconfig.json",
        "fastapi-canon.toml",
    ):
        (project / name).write_bytes(
            (root / "tests/fixtures/projects" / name).read_bytes()
        )
    generated = await _run([sys.executable, "-m", "fastapi_canon", "generate"], project)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    checked = await _run(
        [sys.executable, "-m", "fastapi_canon", "generate", "--check"], project
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    compiled = await _run(
        [node, str(compiler), "-p", str(project / "tsconfig.json")], tmp_path
    )
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    python = tmp_path / "consumer_check.py"
    python.write_text(
        """import asyncio, json, sys
from httpx2 import AsyncClient
from tests.fixtures.projects.consumer import read_events
from tests.fixtures.projects.dist.python.projects_client import ProblemError, ProjectsClient
async def main():
    base = sys.argv[1]
    async with AsyncClient() as http:
        assert await read_events(base, http, 1, limit=1) == [1]
        assert not http.is_closed
        problems = []
        for project in (0, 2):
            try:
                await read_events(base, http, project)
                raise AssertionError("expected a problem")
            except ProblemError as error:
                problems.append(error.problem.code)
        async with ProjectsClient(base, http_client=http) as api:
            project = await api.projects.get(project_id=1)
            assert project.id == 1
            for method in (api.projects.get, api.projects.cancel):
                try:
                    await method(project_id=0)
                    raise AssertionError("expected a problem")
                except ProblemError as error:
                    problems.append(error.code)
            await api.projects.cancel(project_id=1)
        assert not http.is_closed
    assert http.is_closed
    print(json.dumps(problems))
asyncio.run(main())
""",
        encoding="utf-8",
    )
    javascript = tmp_path / "consumer_check.cjs"
    javascript.write_text(
        """const assert = require("node:assert/strict");
const { projectsClient, readEvents } = require("./tests/fixtures/projects/dist/consumer/consumer.js");
const { ApiError, ProblemError, problemFrom } = require("./tests/fixtures/projects/dist/consumer/dist/web/src/index.js");
(async () => {
  const base = process.argv[2];
  const signal = AbortSignal.timeout(10000);
  let refreshes = 0;
  const refreshSession = async signal => {
    refreshes++;
    const response = await fetch(base + "/refresh", { method: "POST", signal });
    assert.equal(response.status, 200);
  };
  const first = projectsClient(base, refreshSession);
  const second = projectsClient(base, refreshSession);
  const missing = error => {
    assert.ok(error instanceof ApiError);
    assert.ok(error instanceof ProblemError);
    assert.equal(error.code, "project_missing");
    assert.equal(problemFrom(error, "project_missing")?.type, "https://api.example.com/problems/project_missing");
    return true;
  };
  try {
    assert.equal((await first.projects.get({ projectId: 1 }, { signal })).id, 1);
    await assert.rejects(first.projects.get({ projectId: 0 }, { signal }), missing);
    assert.deepEqual(await readEvents(first, 1, signal), [1]);
    for (const id of [0, 2]) {
      await assert.rejects(readEvents(first, id, signal), missing);
    }
    await assert.rejects(first.projects.cancel({ projectId: 0 }, { signal }), missing);
    assert.equal(refreshes, 1);
    await first.close();
    await second.projects.cancel({ projectId: 1 }, { signal });
    const controller = new AbortController();
    controller.abort(new Error("cancelled"));
    await assert.rejects(readEvents(second, 1, controller.signal), /cancelled/);
    assert.equal(refreshes, 1);
  } finally {
    await first.close();
    await second.close();
  }
  console.log(JSON.stringify({ refreshed: refreshes, independentConnections: true }));
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
        encoding="utf-8",
    )
    app = create_app()
    session = Session()
    app.add_middleware(Admission, session=session)

    @app.post("/refresh")
    async def refresh() -> bool:
        session.refreshed = True
        session.refreshes += 1
        return True

    async with asyncio.timeout(45), serve(app) as base:
        base = base.replace("ws://", "http://")
        result = await _run([node, str(javascript), base], tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout) == {
            "refreshed": 1,
            "independentConnections": True,
        }
        python_result = await _run([sys.executable, str(python), base], tmp_path)
        assert python_result.returncode == 0, (
            python_result.stdout + python_result.stderr
        )
        assert json.loads(python_result.stdout) == ["project_missing"] * 4
    assert session.refreshes == 1


async def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(
        subprocess.run,
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
