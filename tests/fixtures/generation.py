import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi_canon.cli import main


def write_modules(root: Path, files: Mapping[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")


def save_contract(root: Path, kind: str, document: Mapping[str, Any]) -> Path:
    path = root / "contracts" / f"{kind}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def stream_sdk(language: str) -> dict[str, object]:
    location = (
        {"output": ".", "package": "sdk"} if language == "python" else {"output": "sdk"}
    )
    return {"transports": ["sse"], "language": language, **location}


def run_generate(
    root: Path,
    targets: Mapping[str, Mapping[str, object]],
    *flags: str,
    app: str | None = None,
) -> int:
    lines = ["[codegen]", "version = 2"]
    if app is not None:
        lines.append(f"app = {json.dumps(app)}")
    for name, settings in targets.items():
        lines.append(f"[codegen.targets.{name}]")
        lines.extend(f"{key} = {json.dumps(value)}" for key, value in settings.items())
    config = root / "fastapi-canon.toml"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return main(["generate", "--config", str(config), *flags])
