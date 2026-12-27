from collections.abc import Set
from importlib.resources import files as resource_files
from typing import Any

from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.templating import template_environment

from .fields import fields_module
from .problems import problem_files


def runtime_files(
    flags: Set[str],
    models: SdkModels,
    documents: dict[str, Any],
    *,
    problems: bool,
) -> dict[str, str]:
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    files = {
        "src/context.ts": env.get_template("app-context.ts.j2").render(flags=flags),
        **problem_files(models, operations=problems),
        "src/transport/auth.ts": env.get_template("app-auth.ts.j2").render(flags=flags),
        "src/transport/fields.ts": fields_module(documents),
    }
    if "http" in flags:
        files["src/transport/http.ts"] = env.get_template("app-http.ts").render()
    if flags & {"http", "webrtc", "websocket"}:
        files["src/transport/url.ts"] = env.get_template("app-url.ts").render()
    if "http" in flags or "sse" in flags:
        files["src/transport/http-errors.ts"] = (
            resource_files("fastapi_canon.sse.codegen")
            .joinpath("templates/errors.ts")
            .read_text(encoding="utf-8")
        )
    if "webrtc" in flags:
        files["src/transport/webrtc.ts"] = env.get_template("app-webrtc.ts").render()
        files["src/transport/negotiation.ts"] = env.get_template(
            "app-negotiation.ts"
        ).render()
        files["src/transport/media.ts"] = env.get_template("app-media.ts").render()
        files["src/transport/video.ts"] = env.get_template("app-video.ts").render()
    return files
