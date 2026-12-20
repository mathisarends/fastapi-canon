import argparse
import re
import tomllib
from pathlib import Path
from typing import NamedTuple

_ROOT = Path(__file__).resolve().parents[1]
_MAX_PARAGRAPH_WORDS = 50


class _LongParagraph(NamedTuple):
    line: int
    words: int


def _check_documentation(root: Path = _ROOT) -> list[str]:
    errors: list[str] = []
    canon = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
    legacy = {"fastapi-streams", "fastapi-rpckit", "fastapi-webrtc"}
    for dependencies in (
        canon["project"]["dependencies"],
        *canon["project"]["optional-dependencies"].values(),
    ):
        if any(re.split(r"[\[<>=]", value)[0] in legacy for value in dependencies):
            errors.append("Canon dependencies must not install legacy distributions")
    for folder in ("docs", "examples"):
        for path in (root / folder).rglob("*.md"):
            if (
                path.name == "CHANGELOG.md"
                or "history" in path.parts
                or "node_modules" in path.parts
            ):
                continue
            text = path.read_text("utf-8")
            if re.search(
                r"(?:uv add|pip install) [^\n]*fastapi-(?:streams|rpckit|webrtc)", text
            ):
                errors.append(f"{path.relative_to(root)}: install fastapi-canon extras")
            if re.search(r"from fastapi_(?:streams|rpckit|webrtc)\b", text):
                errors.append(f"{path.relative_to(root)}: use fastapi_canon imports")
            if re.search(
                r"from fastapi_canon\.(?:webrtc"
                r"|integrations\.(?:sse|websockets))\b",
                text,
            ):
                errors.append(f"{path.relative_to(root)}: use current Canon namespaces")
            if folder == "docs":
                errors.extend(
                    f"{path.relative_to(root).as_posix()}:{paragraph.line}: "
                    f"paragraph has {paragraph.words} words "
                    f"(limit {_MAX_PARAGRAPH_WORDS}); "
                    "cut it or use a list, table or example"
                    for paragraph in _long_paragraphs(text)
                )
    return errors


def _long_paragraphs(text: str) -> list[_LongParagraph]:
    found: list[_LongParagraph] = []
    start = words = 0
    in_code = False
    for number, line in enumerate([*text.splitlines(), ""], start=1):
        content = line.strip()
        fence = content.startswith(("```", "~~~"))
        in_code ^= fence
        outside_prose = (
            fence or in_code or not content or content.startswith(("#", "|", "<"))
        )
        if outside_prose or re.match(r"(?:[-*+]|\d+\.)\s", content):
            if words > _MAX_PARAGRAPH_WORDS:
                found.append(_LongParagraph(line=start, words=words))
            words = 0
        if not outside_prose:
            if not words:
                start = number
            words += len(content.split())
    return found


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=_ROOT)
    failures = _check_documentation(parser.parse_args().root)
    for failure in failures:
        print(failure)
    raise SystemExit(bool(failures))
