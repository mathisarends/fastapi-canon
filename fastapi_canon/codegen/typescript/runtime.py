from collections.abc import Set
from importlib.resources import files as resource_files
from typing import Any

from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.problems import problem_runtime
from fastapi_canon.codegen.templating import template_environment

from .fields import fields_module
from .problems import problems_module


def runtime_files(
    flags: Set[str], models: SdkModels, documents: dict[str, Any]
) -> dict[str, str]:
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    files = {
        "src/context.ts": env.get_template("app-context.ts.j2").render(flags=flags),
        "src/problems.ts": problems_module(models),
        "src/runtime/auth.ts": env.get_template("app-auth.ts.j2").render(flags=flags),
        "src/runtime/http-errors.ts": resource_files("fastapi_canon.sse.codegen")
        .joinpath("templates/errors.ts")
        .read_text(encoding="utf-8"),
        "src/runtime/fields.ts": fields_module(documents),
        "src/runtime/http.ts": env.get_template("app-http.ts").render(),
        "src/runtime/problem.ts": problem_runtime("typescript", app_sdk=True),
    }
    if "webrtc" in flags:
        files["src/runtime/webrtc.ts"] = env.get_template("app-webrtc.ts").render()
        files["src/runtime/video.ts"] = env.get_template("app-video.ts").render()
    return files
